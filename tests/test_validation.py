"""Tests for authentication, transport token isolation, and strict input validation."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from client_portal_mcp.auth import generate_api_token
from client_portal_mcp.db import session_scope
from client_portal_mcp.models import ApiToken, AuditLog
from client_portal_mcp.seed import (
    BEACON_CLIENT_ID,
    NORTHWIND_CLIENT_ID,
    NORTHWIND_OVERDUE_REQUEST_ID,
)
from tests.conftest import PortalTestEnv


def test_auth_rejections_missing_malformed_invalid_revoked_expired(
    env: PortalTestEnv,
) -> None:
    # 1. Missing Authorization header
    missing = env.call_http("list_requests", {})
    # 2. Malformed Authorization scheme
    malformed = env.call_http(
        "list_requests", {}, headers={"Authorization": f"Basic {env.northwind_token}"}
    )
    # 3. Unknown well-formed token
    unknown_raw, _, _ = generate_api_token()
    unknown = env.call_http("list_requests", {}, token=unknown_raw)

    # 4. Revoked token
    revoked_raw, revoked_prefix, revoked_hash = generate_api_token()
    # 5. Expired token
    expired_raw, expired_prefix, expired_hash = generate_api_token()
    now = datetime.now(UTC)
    with session_scope(env.session_factory) as session:
        session.add(
            ApiToken(
                id=uuid.uuid4(),
                client_id=NORTHWIND_CLIENT_ID,
                token_prefix=revoked_prefix,
                token_hash=revoked_hash,
                label="revoked-test",
                revoked_at=now - timedelta(minutes=1),
            )
        )
        session.add(
            ApiToken(
                id=uuid.uuid4(),
                client_id=NORTHWIND_CLIENT_ID,
                token_prefix=expired_prefix,
                token_hash=expired_hash,
                label="expired-test",
                expires_at=now - timedelta(minutes=1),
            )
        )

    revoked = env.call_http("list_requests", {}, token=revoked_raw)
    expired = env.call_http("list_requests", {}, token=expired_raw)

    for res in (missing, malformed, unknown, revoked, expired):
        assert res.is_error is True
        assert "API token" in res.text

    with session_scope(env.session_factory) as session:
        outcomes = list(session.execute(select(AuditLog.outcome)).scalars())
    assert outcomes == ["rejected_auth"] * 5


def test_http_does_not_fallback_to_portal_api_token_env(
    env: PortalTestEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PORTAL_API_TOKEN", env.northwind_token)
    res = env.call_http("list_requests", {})
    assert res.is_error is True
    assert "Invalid or missing API token" in res.text


def test_stdio_transport_auth_valid_and_missing(env: PortalTestEnv) -> None:
    tools, valid_res = env.call_stdio("list_requests", {}, token=env.northwind_token)
    assert sorted(t.name for t in tools) == [
        "create_request",
        "get_request",
        "list_requests",
        "send_message",
    ]
    assert valid_res.is_error is False
    assert valid_res.data is not None
    assert valid_res.data["count"] == 4

    _, missing_res = env.call_stdio("list_requests", {}, token=None)
    assert missing_res.is_error is True
    assert "Invalid or missing API token" in missing_res.text

    with session_scope(env.session_factory) as session:
        rows = list(
            session.execute(select(AuditLog).order_by(AuditLog.created_at)).scalars()
        )
    assert [(r.transport, r.outcome) for r in rows] == [
        ("stdio", "success"),
        ("stdio", "rejected_auth"),
    ]


@pytest.mark.parametrize(
    "bad_args",
    [
        {"status": "archived"},
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"offset": -1},
        {"client_id": str(BEACON_CLIENT_ID)},
    ],
)
def test_list_requests_bad_inputs_rejected(
    env: PortalTestEnv, bad_args: dict[str, object]
) -> None:
    res = env.call_http("list_requests", bad_args, token=env.northwind_token)
    assert res.is_error is True


@pytest.mark.parametrize(
    "bad_args",
    [
        {"request_id": "not-a-uuid"},
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID), "client_id": str(BEACON_CLIENT_ID)},
    ],
)
def test_get_request_bad_inputs_rejected(
    env: PortalTestEnv, bad_args: dict[str, object]
) -> None:
    res = env.call_http("get_request", bad_args, token=env.northwind_token)
    assert res.is_error is True


@pytest.mark.parametrize(
    "bad_args",
    [
        {"title": ""},
        {"title": "   \t\n  "},
        {"title": "a" * 201},
        {"title": "bad\x00title"},
        {"title": "Valid title", "due_date": "2020-01-01"},
        {"title": "Valid title", "due_date": "2026-02-30"},
        {"title": "Valid title", "due_date": 1700000000},
        {"title": "Valid title", "confirm": "true"},
        {"title": "Valid title", "client_id": str(BEACON_CLIENT_ID)},
        {"title": "Valid title", "status": "done"},
    ],
)
def test_create_request_bad_inputs_rejected(
    env: PortalTestEnv, bad_args: dict[str, object]
) -> None:
    res = env.call_http("create_request", bad_args, token=env.northwind_token)
    assert res.is_error is True


@pytest.mark.parametrize(
    "bad_args",
    [
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID), "body": ""},
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID), "body": "   "},
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID), "body": "x" * 5001},
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID), "body": "hello\x00world"},
        {"request_id": "bad-uuid", "body": "Valid message"},
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Spoof attempt",
            "sender_type": "team",
        },
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Client override attempt",
            "client_id": str(BEACON_CLIENT_ID),
        },
    ],
)
def test_send_message_bad_inputs_rejected(
    env: PortalTestEnv, bad_args: dict[str, object]
) -> None:
    res = env.call_http("send_message", bad_args, token=env.northwind_token)
    assert res.is_error is True


def test_unknown_tool_rejected_and_audited(env: PortalTestEnv) -> None:
    res = env.call_http("delete_all_requests", {"force": True}, token=env.northwind_token)
    assert res.is_error is True
    assert "Unknown tool" in res.text

    with session_scope(env.session_factory) as session:
        row = session.execute(select(AuditLog)).scalar_one()
        assert row.tool_name == "delete_all_requests"
        assert row.outcome == "rejected_validation"
        assert row.client_id == NORTHWIND_CLIENT_ID


def test_seeded_overdue_request_can_be_read(env: PortalTestEnv) -> None:
    res = env.call_http(
        "get_request",
        {"request_id": str(NORTHWIND_OVERDUE_REQUEST_ID)},
        token=env.northwind_token,
    )
    assert res.is_error is False
    assert res.data is not None
    assert res.data["due_date"] is not None
    assert res.data["status"] == "open"
