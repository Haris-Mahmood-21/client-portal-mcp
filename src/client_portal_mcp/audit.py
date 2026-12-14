"""Append-only, redacted, fail-closed audit logging helpers."""

import json
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from client_portal_mcp.db import session_scope
from client_portal_mcp.models import AuditLog

SENSITIVE_KEY_MARKERS = (
    "token",
    "authorization",
    "api_key",
    "apikey",
    "secret",
    "password",
)


def _strip_null_bytes(value: str) -> str:
    return value.replace("\x00", "")


def redact_and_normalize(value: Any) -> Any:
    """Recursively normalize values for JSONB storage and redact sensitive keys."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key_str = _strip_null_bytes(str(raw_key))
            lowered = key_str.lower()
            if any(marker in lowered for marker in SENSITIVE_KEY_MARKERS):
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = redact_and_normalize(item)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [redact_and_normalize(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        return _strip_null_bytes(value)
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return _strip_null_bytes(str(value))


def prepare_audit_input(
    raw_input: dict[str, Any], max_chars: int
) -> tuple[dict[str, Any], bool]:
    """Redact and cap raw tool input for audit_log.input_json."""
    normalized = redact_and_normalize(raw_input)
    if not isinstance(normalized, dict):
        normalized = {"value": normalized}
    serialized = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(serialized) <= max_chars:
        return normalized, False
    return {"truncated_preview": serialized[:max_chars]}, True


def prepare_audit_result(result_text: str, max_chars: int) -> tuple[str, bool]:
    """Strip null bytes and cap result text for audit_log.result_text."""
    cleaned = _strip_null_bytes(result_text)
    if len(cleaned) <= max_chars:
        return cleaned, False
    return cleaned[:max_chars], True


def record_audit_in_session(
    session: Session,
    *,
    client_id: uuid.UUID | None,
    api_token_id: uuid.UUID | None,
    transport: str,
    tool_name: str,
    raw_input: dict[str, Any],
    outcome: str,
    affected_ids: dict[str, Any],
    result_text: str,
    max_chars: int,
) -> AuditLog:
    """Insert an AuditLog row inside an existing session/transaction and flush it."""
    input_json, input_truncated = prepare_audit_input(raw_input, max_chars)
    bounded_result, result_truncated = prepare_audit_result(result_text, max_chars)
    normalized_affected = redact_and_normalize(affected_ids)
    if not isinstance(normalized_affected, dict):
        normalized_affected = {}

    entry = AuditLog(
        id=uuid.uuid4(),
        client_id=client_id,
        api_token_id=api_token_id,
        transport=transport,
        tool_name=tool_name,
        input_json=input_json,
        input_truncated=input_truncated,
        outcome=outcome,
        affected_ids=normalized_affected,
        result_text=bounded_result,
        result_truncated=result_truncated,
    )
    session.add(entry)
    session.flush()
    return entry


def record_audit_isolated(
    session_factory: sessionmaker[Session],
    *,
    client_id: uuid.UUID | None,
    api_token_id: uuid.UUID | None,
    transport: str,
    tool_name: str,
    raw_input: dict[str, Any],
    outcome: str,
    affected_ids: dict[str, Any],
    result_text: str,
    max_chars: int,
) -> AuditLog:
    """Persist an AuditLog entry in a fresh independent transaction (used for rejections)."""
    with session_scope(session_factory) as session:
        return record_audit_in_session(
            session,
            client_id=client_id,
            api_token_id=api_token_id,
            transport=transport,
            tool_name=tool_name,
            raw_input=raw_input,
            outcome=outcome,
            affected_ids=affected_ids,
            result_text=result_text,
            max_chars=max_chars,
        )
