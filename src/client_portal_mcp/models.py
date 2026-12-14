"""SQLAlchemy 2.0 ORM models and domain constraints for the Client Portal MCP server."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    Text,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

REQUEST_STATUSES = ("open", "in_progress", "in_review", "done", "cancelled")
CLOSED_REQUEST_STATUSES = ("done", "cancelled")
SENDER_TYPES = ("client", "team")
CONFIRMABLE_TOOLS = ("create_request", "send_message")
TRANSPORTS = ("http", "stdio")
AUDIT_OUTCOMES = (
    "success",
    "preview",
    "rejected_auth",
    "rejected_validation",
    "rejected_not_found",
    "rejected_cross_tenant",
    "rejected_confirmation",
    "rejected_state",
    "error_internal",
)


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class Base(DeclarativeBase):
    """Declarative base with consistent constraint/index naming."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Client(Base):
    """A client workspace isolated by API tokens."""

    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApiToken(Base):
    """Hashed per-client API token (raw token is never stored)."""

    __tablename__ = "api_tokens"
    __table_args__ = (
        Index("ix_api_tokens_token_prefix", "token_prefix"),
        Index("ix_api_tokens_client_id", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Request(Base):
    """A client request owned by a single client workspace."""

    __tablename__ = "requests"
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="title_non_empty"),
        CheckConstraint(f"status IN ({_sql_in(REQUEST_STATUSES)})", name="valid_status"),
        Index("ix_requests_client_id_status", "client_id", "status"),
        Index(
            "ix_requests_client_id_created_at_id",
            "client_id",
            desc("created_at"),
            desc("id"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'open'")
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Message(Base):
    """A message belonging to a request thread."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            f"sender_type IN ({_sql_in(SENDER_TYPES)})", name="valid_sender_type"
        ),
        CheckConstraint(
            "length(trim(sender_name)) > 0", name="sender_name_non_empty"
        ),
        CheckConstraint("length(trim(body)) > 0", name="body_non_empty"),
        Index("ix_messages_request_id_created_at_id", "request_id", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("requests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sender_type: Mapped[str] = mapped_column(Text, nullable=False)
    sender_name: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PendingAction(Base):
    """Single-use, time-limited, argument-bound confirmation token for write tools."""

    __tablename__ = "pending_actions"
    __table_args__ = (
        CheckConstraint(
            f"tool_name IN ({_sql_in(CONFIRMABLE_TOOLS)})", name="valid_tool_name"
        ),
        Index("ix_pending_actions_client_id_expires_at", "client_id", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    args_hash: Mapped[str] = mapped_column(Text, nullable=False)
    preview_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLog(Base):
    """Append-only internal audit log covering both accepted and rejected tool calls."""

    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint(
            f"transport IN ({_sql_in(TRANSPORTS)})", name="valid_transport"
        ),
        CheckConstraint(
            f"outcome IN ({_sql_in(AUDIT_OUTCOMES)})", name="valid_outcome"
        ),
        Index("ix_audit_log_created_at", desc("created_at")),
        Index("ix_audit_log_client_id_created_at", "client_id", desc("created_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=True,
    )
    api_token_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_tokens.id", ondelete="RESTRICT"),
        nullable=True,
    )
    transport: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    input_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    affected_ids: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    result_text: Mapped[str] = mapped_column(Text, nullable=False)
    result_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
