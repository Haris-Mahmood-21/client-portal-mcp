"""Typed domain errors mapping external messages and internal audit outcomes."""

from typing import Any


class PortalError(Exception):
    """Base error for predictable tool failures and internal audit classification."""

    default_message = "Request failed."
    default_audit_outcome = "error_internal"

    def __init__(
        self,
        message: str | None = None,
        *,
        audit_outcome: str | None = None,
        affected_ids: dict[str, Any] | None = None,
    ) -> None:
        resolved_message = message if message is not None else self.default_message
        super().__init__(resolved_message)
        self.message = resolved_message
        self.audit_outcome = (
            audit_outcome if audit_outcome is not None else self.default_audit_outcome
        )
        self.affected_ids = dict(affected_ids) if affected_ids is not None else {}


class AuthenticationError(PortalError):
    """Raised when an API token is missing, malformed, revoked, expired, or unknown."""

    default_message = "Invalid or missing API token."
    default_audit_outcome = "rejected_auth"


class ValidationFailedError(PortalError):
    """Raised when tool arguments fail Pydantic or domain validation."""

    default_message = "Validation failed."
    default_audit_outcome = "rejected_validation"


class ResourceNotFoundError(PortalError):
    """Raised when a target resource does not exist (uniform external error)."""

    default_message = "Request not found."
    default_audit_outcome = "rejected_not_found"


class CrossTenantAccessError(ResourceNotFoundError):
    """Raised when a resource belongs to another client.

    External message stays identical to ResourceNotFoundError or ConfirmationError;
    audit_outcome records rejected_cross_tenant internally only.
    """

    default_message = "Request not found."
    default_audit_outcome = "rejected_cross_tenant"


class ConfirmationError(PortalError):
    """Raised when two-step confirmation flags or confirmation_id are invalid."""

    default_message = "Invalid or expired confirmation."
    default_audit_outcome = "rejected_confirmation"


class InvalidStateError(PortalError):
    """Raised when a target resource is in a state that disallows the action."""

    default_message = "Action is not allowed in the current request state."
    default_audit_outcome = "rejected_state"


class AuditWriteError(PortalError):
    """Raised when fail-closed audit persistence fails."""

    default_message = "Internal server error."
    default_audit_outcome = "error_internal"
