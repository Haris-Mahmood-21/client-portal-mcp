"""Core domain service enforcing tenant isolation, confirmation, and fail-closed auditing."""

import json
import uuid
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import asc, desc, func, select
from sqlalchemy.orm import Session, sessionmaker

from client_portal_mcp.audit import record_audit_in_session, record_audit_isolated
from client_portal_mcp.auth import AuthenticatedClient, authenticate_token
from client_portal_mcp.confirm import (
    compute_args_hash,
    consume_pending_action_atomic,
    create_pending_action,
    validate_confirm_flags,
)
from client_portal_mcp.errors import (
    AuditWriteError,
    CrossTenantAccessError,
    InvalidStateError,
    PortalError,
    ResourceNotFoundError,
    ValidationFailedError,
)
from client_portal_mcp.models import CLOSED_REQUEST_STATUSES, Message, Request
from client_portal_mcp.schemas import (
    ActionPreviewOutput,
    CreateRequestInput,
    CreateRequestOutput,
    GetRequestInput,
    GetRequestOutput,
    ListRequestsInput,
    ListRequestsOutput,
    MessageItem,
    RequestSummary,
    SendMessageInput,
    SendMessageOutput,
    format_validation_error,
    wrap_untrusted,
)

InputModelT = TypeVar("InputModelT", bound=BaseModel)


class PortalService:
    """Server-side business logic with strict client_id scoping and fail-closed auditing."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        confirmation_ttl_seconds: int = 300,
        audit_max_text_chars: int = 4096,
    ) -> None:
        self.session_factory = session_factory
        self.confirmation_ttl_seconds = confirmation_ttl_seconds
        self.audit_max_text_chars = audit_max_text_chars

    def list_requests(
        self,
        *,
        raw_token: str | None,
        transport: str,
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        """List requests belonging exclusively to the authenticated client."""
        return self._execute_tool(
            raw_token=raw_token,
            transport=transport,
            tool_name="list_requests",
            raw_args=raw_args,
            input_model=ListRequestsInput,
            handler=self._handle_list_requests,
        )

    def get_request(
        self,
        *,
        raw_token: str | None,
        transport: str,
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        """Fetch a single request and its messages for the authenticated client."""
        return self._execute_tool(
            raw_token=raw_token,
            transport=transport,
            tool_name="get_request",
            raw_args=raw_args,
            input_model=GetRequestInput,
            handler=self._handle_get_request,
        )

    def create_request(
        self,
        *,
        raw_token: str | None,
        transport: str,
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        """Preview or confirm creating a new open request for the authenticated client."""
        return self._execute_tool(
            raw_token=raw_token,
            transport=transport,
            tool_name="create_request",
            raw_args=raw_args,
            input_model=CreateRequestInput,
            handler=self._handle_create_request,
        )

    def send_message(
        self,
        *,
        raw_token: str | None,
        transport: str,
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        """Preview or confirm sending a client message on an open/active request."""
        return self._execute_tool(
            raw_token=raw_token,
            transport=transport,
            tool_name="send_message",
            raw_args=raw_args,
            input_model=SendMessageInput,
            handler=self._handle_send_message,
        )

    def _execute_tool(
        self,
        *,
        raw_token: str | None,
        transport: str,
        tool_name: str,
        raw_args: dict[str, Any],
        input_model: type[InputModelT],
        handler: Callable[
            [Session, AuthenticatedClient, InputModelT],
            tuple[dict[str, Any], str, dict[str, Any]],
        ],
    ) -> dict[str, Any]:
        session = self.session_factory()
        auth: AuthenticatedClient | None = None
        try:
            auth = authenticate_token(session, raw_token)
            try:
                validated = input_model.model_validate(raw_args)
            except ValidationError as exc:
                raise ValidationFailedError(format_validation_error(exc)) from exc

            result_dict, outcome, affected_ids = handler(session, auth, validated)
            result_summary = json.dumps(result_dict, sort_keys=True, ensure_ascii=False)
            try:
                record_audit_in_session(
                    session,
                    client_id=auth.client_id,
                    api_token_id=auth.api_token_id,
                    transport=transport,
                    tool_name=tool_name,
                    raw_input=raw_args,
                    outcome=outcome,
                    affected_ids=affected_ids,
                    result_text=result_summary,
                    max_chars=self.audit_max_text_chars,
                )
                session.commit()
            except Exception as audit_exc:
                session.rollback()
                raise AuditWriteError("Internal server error.") from audit_exc
            return result_dict
        except AuditWriteError:
            session.rollback()
            raise
        except PortalError as err:
            session.rollback()
            session.close()
            self._record_rejection_audit(
                auth=auth,
                transport=transport,
                tool_name=tool_name,
                raw_input=raw_args,
                outcome=err.audit_outcome,
                affected_ids=err.affected_ids,
                result_text=err.message,
            )
            raise
        except Exception as exc:
            session.rollback()
            session.close()
            self._record_rejection_audit(
                auth=auth,
                transport=transport,
                tool_name=tool_name,
                raw_input=raw_args,
                outcome="error_internal",
                affected_ids={},
                result_text="Internal server error.",
            )
            raise PortalError("Internal server error.", audit_outcome="error_internal") from exc
        finally:
            session.close()

    def _record_rejection_audit(
        self,
        *,
        auth: AuthenticatedClient | None,
        transport: str,
        tool_name: str,
        raw_input: dict[str, Any],
        outcome: str,
        affected_ids: dict[str, Any],
        result_text: str,
    ) -> None:
        try:
            record_audit_isolated(
                self.session_factory,
                client_id=auth.client_id if auth is not None else None,
                api_token_id=auth.api_token_id if auth is not None else None,
                transport=transport,
                tool_name=tool_name,
                raw_input=raw_input,
                outcome=outcome,
                affected_ids=affected_ids,
                result_text=result_text,
                max_chars=self.audit_max_text_chars,
            )
        except Exception as audit_exc:
            raise AuditWriteError("Internal server error.") from audit_exc

    def _raise_missing_request(
        self,
        session: Session,
        *,
        request_id: uuid.UUID,
        client_id: uuid.UUID,
    ) -> None:
        exists_anywhere = session.execute(
            select(Request.id).where(Request.id == request_id)
        ).scalar_one_or_none()
        affected = {"request_id": str(request_id)}
        if exists_anywhere is not None:
            # Cross-tenant distinction is strictly internal to audit_log.
            raise CrossTenantAccessError("Request not found.", affected_ids=affected)
        raise ResourceNotFoundError("Request not found.", affected_ids=affected)

    def _handle_list_requests(
        self,
        session: Session,
        auth: AuthenticatedClient,
        params: ListRequestsInput,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        stmt = select(Request).where(Request.client_id == auth.client_id)
        if params.status is not None:
            stmt = stmt.where(Request.status == params.status)
        stmt = (
            stmt.order_by(desc(Request.created_at), desc(Request.id))
            .limit(params.limit)
            .offset(params.offset)
        )
        rows = session.execute(stmt).scalars().all()
        summaries = [
            RequestSummary(
                id=row.id,
                title=wrap_untrusted(row.title),
                status=row.status,
                due_date=row.due_date,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
        output = ListRequestsOutput(
            requests=summaries,
            limit=params.limit,
            offset=params.offset,
            count=len(summaries),
        ).model_dump(mode="json")
        return output, "success", {}

    def _handle_get_request(
        self,
        session: Session,
        auth: AuthenticatedClient,
        params: GetRequestInput,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        req = session.execute(
            select(Request).where(
                Request.id == params.request_id,
                Request.client_id == auth.client_id,
            )
        ).scalar_one_or_none()
        if req is None:
            self._raise_missing_request(
                session, request_id=params.request_id, client_id=auth.client_id
            )
        assert req is not None

        messages = (
            session.execute(
                select(Message)
                .join(Request, Message.request_id == Request.id)
                .where(
                    Message.request_id == req.id,
                    Request.client_id == auth.client_id,
                )
                .order_by(asc(Message.created_at), asc(Message.id))
            )
            .scalars()
            .all()
        )
        output = GetRequestOutput(
            id=req.id,
            title=wrap_untrusted(req.title),
            status=req.status,
            due_date=req.due_date,
            created_at=req.created_at,
            updated_at=req.updated_at,
            messages=[
                MessageItem(
                    id=msg.id,
                    sender_type=msg.sender_type,
                    sender_name=msg.sender_name,
                    body=wrap_untrusted(msg.body),
                    created_at=msg.created_at,
                )
                for msg in messages
            ],
        ).model_dump(mode="json")
        return output, "success", {"request_id": str(req.id)}

    def _handle_create_request(
        self,
        session: Session,
        auth: AuthenticatedClient,
        params: CreateRequestInput,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        mode = validate_confirm_flags(params.confirm, params.confirmation_id)
        canonical_args = {
            "title": params.title,
            "due_date": params.due_date.isoformat() if params.due_date is not None else None,
        }
        args_hash = compute_args_hash(canonical_args)

        if mode == "preview":
            action_preview = {
                "action": "create_request",
                "title": wrap_untrusted(params.title).model_dump(mode="json"),
                "status": "open",
                "due_date": canonical_args["due_date"],
            }
            pending = create_pending_action(
                session,
                client_id=auth.client_id,
                tool_name="create_request",
                args_hash=args_hash,
                preview_payload=action_preview,
                ttl_seconds=self.confirmation_ttl_seconds,
            )
            output = ActionPreviewOutput(
                confirmation_id=pending.id,
                tool_name="create_request",
                expires_at=pending.expires_at,
                action_preview=action_preview,
            ).model_dump(mode="json")
            return output, "preview", {"confirmation_id": str(pending.id)}

        assert params.confirmation_id is not None
        claimed_id = consume_pending_action_atomic(
            session,
            confirmation_id=params.confirmation_id,
            client_id=auth.client_id,
            tool_name="create_request",
            args_hash=args_hash,
        )
        req = Request(
            id=uuid.uuid4(),
            client_id=auth.client_id,
            title=params.title,
            status="open",
            due_date=params.due_date,
        )
        session.add(req)
        session.flush()

        output = CreateRequestOutput(
            request=RequestSummary(
                id=req.id,
                title=wrap_untrusted(req.title),
                status=req.status,
                due_date=req.due_date,
                created_at=req.created_at,
                updated_at=req.updated_at,
            ),
            confirmation_id=claimed_id,
        ).model_dump(mode="json")
        return (
            output,
            "success",
            {"request_id": str(req.id), "confirmation_id": str(claimed_id)},
        )

    def _handle_send_message(
        self,
        session: Session,
        auth: AuthenticatedClient,
        params: SendMessageInput,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        mode = validate_confirm_flags(params.confirm, params.confirmation_id)
        canonical_args = {
            "request_id": str(params.request_id),
            "body": params.body,
        }
        args_hash = compute_args_hash(canonical_args)

        if mode == "preview":
            req = session.execute(
                select(Request).where(
                    Request.id == params.request_id,
                    Request.client_id == auth.client_id,
                )
            ).scalar_one_or_none()
            if req is None:
                self._raise_missing_request(
                    session, request_id=params.request_id, client_id=auth.client_id
                )
            assert req is not None
            if req.status in CLOSED_REQUEST_STATUSES:
                raise InvalidStateError(
                    f"Cannot send messages to a request with status '{req.status}'.",
                    affected_ids={"request_id": str(req.id)},
                )

            action_preview = {
                "action": "send_message",
                "request_id": str(req.id),
                "request_title": wrap_untrusted(req.title).model_dump(mode="json"),
                "sender_type": "client",
                "sender_name": auth.client_name,
                "body": wrap_untrusted(params.body).model_dump(mode="json"),
            }
            pending = create_pending_action(
                session,
                client_id=auth.client_id,
                tool_name="send_message",
                args_hash=args_hash,
                preview_payload=action_preview,
                ttl_seconds=self.confirmation_ttl_seconds,
            )
            output = ActionPreviewOutput(
                confirmation_id=pending.id,
                tool_name="send_message",
                expires_at=pending.expires_at,
                action_preview=action_preview,
            ).model_dump(mode="json")
            return (
                output,
                "preview",
                {"request_id": str(req.id), "confirmation_id": str(pending.id)},
            )

        assert params.confirmation_id is not None
        # Lock and re-check request ownership and status inside the confirm transaction.
        req = session.execute(
            select(Request)
            .where(
                Request.id == params.request_id,
                Request.client_id == auth.client_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if req is None:
            self._raise_missing_request(
                session, request_id=params.request_id, client_id=auth.client_id
            )
        assert req is not None
        if req.status in CLOSED_REQUEST_STATUSES:
            raise InvalidStateError(
                f"Cannot send messages to a request with status '{req.status}'.",
                affected_ids={
                    "request_id": str(req.id),
                    "confirmation_id": str(params.confirmation_id),
                },
            )

        claimed_id = consume_pending_action_atomic(
            session,
            confirmation_id=params.confirmation_id,
            client_id=auth.client_id,
            tool_name="send_message",
            args_hash=args_hash,
        )
        msg = Message(
            id=uuid.uuid4(),
            request_id=req.id,
            sender_type="client",
            sender_name=auth.client_name,
            body=params.body,
        )
        session.add(msg)
        req.updated_at = func.now()
        session.flush()

        output = SendMessageOutput(
            request_id=req.id,
            message=MessageItem(
                id=msg.id,
                sender_type=msg.sender_type,
                sender_name=msg.sender_name,
                body=wrap_untrusted(msg.body),
                created_at=msg.created_at,
            ),
            confirmation_id=claimed_id,
        ).model_dump(mode="json")
        return (
            output,
            "success",
            {
                "request_id": str(req.id),
                "message_id": str(msg.id),
                "confirmation_id": str(claimed_id),
            },
        )
