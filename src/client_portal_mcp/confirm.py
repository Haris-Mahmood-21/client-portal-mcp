"""Two-step confirmation helpers: canonical argument hashing and atomic claiming."""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from client_portal_mcp.errors import ConfirmationError, CrossTenantAccessError
from client_portal_mcp.models import PendingAction


def validate_confirm_flags(
    confirm: bool, confirmation_id: uuid.UUID | None
) -> Literal["preview", "confirm"]:
    """Validate the (confirm, confirmation_id) combination and return the execution mode."""
    if not confirm and confirmation_id is None:
        return "preview"
    if confirm and confirmation_id is not None:
        return "confirm"
    if confirm and confirmation_id is None:
        raise ConfirmationError(
            "Preview required before confirming. "
            "Call with confirm=false first to obtain a confirmation_id."
        )
    raise ConfirmationError(
        "confirmation_id cannot be provided when confirm=false. Set confirm=true to confirm.",
        affected_ids={"confirmation_id": str(confirmation_id)},
    )


def compute_args_hash(canonical_args: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest from canonical post-validation args."""
    payload = json.dumps(
        canonical_args,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def create_pending_action(
    session: Session,
    *,
    client_id: uuid.UUID,
    tool_name: str,
    args_hash: str,
    preview_payload: dict[str, Any],
    ttl_seconds: int,
) -> PendingAction:
    """Insert a single-use, expiring PendingAction row and flush it to obtain timestamps."""
    action = PendingAction(
        id=uuid.uuid4(),
        client_id=client_id,
        tool_name=tool_name,
        args_hash=args_hash,
        preview_payload=preview_payload,
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
    )
    session.add(action)
    session.flush()
    return action


def consume_pending_action_atomic(
    session: Session,
    *,
    confirmation_id: uuid.UUID,
    client_id: uuid.UUID,
    tool_name: str,
    args_hash: str,
) -> uuid.UUID:
    """Atomically claim an unused, unexpired PendingAction bound to client/tool/args_hash."""
    stmt = (
        update(PendingAction)
        .where(
            PendingAction.id == confirmation_id,
            PendingAction.client_id == client_id,
            PendingAction.tool_name == tool_name,
            PendingAction.args_hash == args_hash,
            PendingAction.used_at.is_(None),
            PendingAction.expires_at > func.now(),
        )
        .values(used_at=func.now())
        .returning(PendingAction.id)
    )
    claimed_id = session.execute(stmt).scalar_one_or_none()
    if claimed_id is not None:
        return claimed_id

    owner_id = session.execute(
        select(PendingAction.client_id).where(PendingAction.id == confirmation_id)
    ).scalar_one_or_none()
    affected = {"confirmation_id": str(confirmation_id)}
    if owner_id is not None and owner_id != client_id:
        raise CrossTenantAccessError(
            "Invalid or expired confirmation.",
            affected_ids=affected,
        )
    raise ConfirmationError(
        "Invalid or expired confirmation.",
        affected_ids=affected,
    )
