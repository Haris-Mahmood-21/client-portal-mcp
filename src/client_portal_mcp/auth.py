"""API token generation, SHA-256 verification, and transport-isolated token extraction."""

import hashlib
import hmac
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from client_portal_mcp.errors import AuthenticationError
from client_portal_mcp.models import ApiToken, Client

TOKEN_NAMESPACE = "cp"
STDIO_TOKEN_ENV_VAR = "PORTAL_API_TOKEN"
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


@dataclass(frozen=True, slots=True)
class AuthenticatedClient:
    """Server-resolved client identity derived exclusively from a verified API token."""

    client_id: uuid.UUID
    client_name: str
    client_slug: str
    api_token_id: uuid.UUID


def hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw API token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_api_token() -> tuple[str, str, str]:
    """Generate a high-entropy token and return (raw_token, token_prefix, token_hash)."""
    prefix_hex = secrets.token_hex(6)
    secret_part = secrets.token_urlsafe(32)
    raw_token = f"{TOKEN_NAMESPACE}_{prefix_hex}_{secret_part}"
    token_prefix = f"{TOKEN_NAMESPACE}_{prefix_hex}"
    return raw_token, token_prefix, hash_token(raw_token)


def extract_token_prefix(raw_token: str) -> str | None:
    """Validate token structure and return its non-secret lookup prefix, or None."""
    if not raw_token or "\x00" in raw_token or any(ch.isspace() for ch in raw_token):
        return None
    parts = raw_token.split("_", maxsplit=2)
    if len(parts) != 3:
        return None
    namespace, prefix_hex, secret_part = parts
    if namespace != TOKEN_NAMESPACE:
        return None
    if len(prefix_hex) != 12 or not all(ch in _HEX_CHARS for ch in prefix_hex):
        return None
    if len(secret_part) < 16:
        return None
    return f"{TOKEN_NAMESPACE}_{prefix_hex.lower()}"


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Extract a Bearer token from an HTTP Authorization header without env fallback."""
    if not authorization_header or "\x00" in authorization_header:
        return None
    parts = authorization_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1] or None


def get_stdio_token() -> str | None:
    """Read the API token from PORTAL_API_TOKEN.

    Strictly for stdio transport mode; Streamable HTTP mode must never call this.
    """
    raw = os.environ.get(STDIO_TOKEN_ENV_VAR, "").strip()
    return raw or None


def authenticate_token(session: Session, raw_token: str | None) -> AuthenticatedClient:
    """Authenticate a raw token via prefix lookup and constant-time digest comparison."""
    if raw_token is None:
        raise AuthenticationError("Invalid or missing API token.")

    prefix = extract_token_prefix(raw_token)
    if prefix is None:
        raise AuthenticationError("Invalid or missing API token.")

    rows = session.execute(
        select(ApiToken, Client)
        .join(Client, ApiToken.client_id == Client.id)
        .where(ApiToken.token_prefix == prefix)
    ).all()

    candidate_hash = hash_token(raw_token)
    matched_row: tuple[ApiToken, Client] | None = None
    for api_token, client in rows:
        if hmac.compare_digest(api_token.token_hash, candidate_hash):
            matched_row = (api_token, client)

    if matched_row is None:
        raise AuthenticationError("Invalid or revoked API token.")

    api_token, client = matched_row
    now = datetime.now(UTC)
    if api_token.revoked_at is not None:
        raise AuthenticationError("Invalid or revoked API token.")
    if api_token.expires_at is not None and api_token.expires_at <= now:
        raise AuthenticationError("Invalid or revoked API token.")

    return AuthenticatedClient(
        client_id=client.id,
        client_name=client.name,
        client_slug=client.slug,
        api_token_id=api_token.id,
    )
