"""Tests for append-only audit logging, redaction, truncation, and fail-closed writes."""

import json
import uuid

import pytest
from sqlalchemy import select

from client_portal_mcp.db import session_scope
from client_portal_mcp.models import AuditLog, PendingAction, Request
from client_portal_mcp.seed import BEACON_TARGET_REQUEST_ID, NORTHWIND_CLIENT_ID
from client_portal_mcp.service import PortalService
from tests.conftest import PortalTestEnv


def test_audit_records_all_outcomes_and_links_preview_to_confirm(
    env: PortalTestEnv,
) -> None:
    # 1. Read
    env.call_http("list_requests", {}, token=env.northwind_token)
    # 2. Preview
    preview = env.call_http(
        "create_request",
        {"title": "Audit lifecycle check"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]
    # 3. Confirm
    confirmed = env.call_http(
        "create_request",
        {"title": "Audit lifecycle check", "confirm": True, "confirmation_id": conf_id},
        token=env.northwind_token,
    )
    assert confirmed.data is not None
    req_id = confirmed.data["request"]["id"]
    # 4. Rejected validation
    env.call_http("create_request", {"title": "   "}, token=env.northwind_token)
    # 5. Rejected auth
    env.call_http("list_requests", {})
    # 6. Rejected cross-tenant
    env.call_http(
        "get_request",
        {"request_id": str(BEACON_TARGET_REQUEST_ID)},
        token=env.northwind_token,
    )

    with session_scope(env.session_factory) as session:
        rows = list(session.execute(select(AuditLog).order_by(AuditLog.created_at)).scalars())

    assert [r.outcome for r in rows] == [
        "success",
        "preview",
        "success",
        "rejected_validation",
        "rejected_auth",
        "rejected_cross_tenant",
    ]
    assert rows[1].affected_ids == {"confirmation_id": conf_id}
    assert rows[2].affected_ids == {"request_id": req_id, "confirmation_id": conf_id}
    assert rows[4].client_id is None
    assert rows[4].api_token_id is None
    assert rows[5].client_id == NORTHWIND_CLIENT_ID


def test_raw_tokens_and_sensitive_keys_never_appear_in_audit_log(
    env: PortalTestEnv,
) -> None:
    env.call_http("list_requests", {}, token=env.northwind_token)
    env.call_http(
        "create_request",
        {
            "title": "Should be rejected",
            "api_token": env.northwind_token,
            "secret": "super-secret-value",
            "password": "my-password",
        },
        token=env.northwind_token,
    )

    with session_scope(env.session_factory) as session:
        rows = list(session.execute(select(AuditLog)).scalars())

    assert len(rows) == 2
    for row in rows:
        serialized = json.dumps(
            {
                "input_json": row.input_json,
                "affected_ids": row.affected_ids,
                "result_text": row.result_text,
            }
        )
        assert env.northwind_token not in serialized
        assert env.beacon_token not in serialized
        assert "super-secret-value" not in serialized
        assert "my-password" not in serialized

    rejected_row = rows[1]
    assert rejected_row.input_json["api_token"] == "[REDACTED]"
    assert rejected_row.input_json["secret"] == "[REDACTED]"
    assert rejected_row.input_json["password"] == "[REDACTED]"


def test_audit_truncation_flags(env: PortalTestEnv) -> None:
    small_service = PortalService(
        env.session_factory,
        confirmation_ttl_seconds=300,
        audit_max_text_chars=256,
    )
    res_ok = env.call_http(
        "list_requests", {}, token=env.northwind_token, service=small_service
    )
    assert res_ok.is_error is False

    res_big_rejected = env.call_http(
        "send_message",
        {
            "request_id": str(BEACON_TARGET_REQUEST_ID),
            "body": "Z" * 1000,
        },
        token=env.northwind_token,
        service=small_service,
    )
    assert res_big_rejected.is_error is True

    with session_scope(env.session_factory) as session:
        rows = list(session.execute(select(AuditLog).order_by(AuditLog.created_at)).scalars())

    assert len(rows) == 2
    assert rows[0].result_truncated is True
    assert len(rows[0].result_text) == 256
    assert rows[1].input_truncated is True
    assert "truncated_preview" in rows[1].input_json


def test_audit_fail_closed_rolls_back_confirmed_write(
    env: PortalTestEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Must roll back if audit fails"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr("client_portal_mcp.service.record_audit_in_session", _boom)

    confirm_res = env.call_http(
        "create_request",
        {
            "title": "Must roll back if audit fails",
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert confirm_res.is_error is True
    assert confirm_res.text == "Internal server error."

    with session_scope(env.session_factory) as session:
        reqs = list(session.execute(select(Request)).scalars())
        pending = session.get(PendingAction, uuid.UUID(conf_id))
        assert len(reqs) == 8  # Write rolled back completely
        assert pending is not None
        assert pending.used_at is None  # Claim also rolled back
