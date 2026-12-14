"""Tests for strict multi-tenant client isolation and uniform error parity."""

import uuid

from sqlalchemy import desc, select

from client_portal_mcp.db import session_scope
from client_portal_mcp.models import AuditLog, Message, PendingAction, Request
from client_portal_mcp.seed import (
    BEACON_ACTIVE_REQUEST_ID,
    BEACON_CANCELLED_REQUEST_ID,
    BEACON_CLIENT_ID,
    BEACON_REVIEW_REQUEST_ID,
    BEACON_TARGET_REQUEST_ID,
    NORTHWIND_CLIENT_ID,
    NORTHWIND_DONE_REQUEST_ID,
    NORTHWIND_INJECTION_REQUEST_ID,
    NORTHWIND_OVERDUE_REQUEST_ID,
    NORTHWIND_REVIEW_REQUEST_ID,
)
from tests.conftest import PortalTestEnv

NORTHWIND_SEEDED_IDS = {
    str(NORTHWIND_INJECTION_REQUEST_ID),
    str(NORTHWIND_OVERDUE_REQUEST_ID),
    str(NORTHWIND_REVIEW_REQUEST_ID),
    str(NORTHWIND_DONE_REQUEST_ID),
}

BEACON_SEEDED_IDS = {
    str(BEACON_TARGET_REQUEST_ID),
    str(BEACON_ACTIVE_REQUEST_ID),
    str(BEACON_CANCELLED_REQUEST_ID),
    str(BEACON_REVIEW_REQUEST_ID),
}


def test_list_requests_scoped_to_authenticated_client(env: PortalTestEnv) -> None:
    nw_res = env.call_http("list_requests", {}, token=env.northwind_token)
    assert nw_res.is_error is False
    assert nw_res.data is not None
    nw_ids = {item["id"] for item in nw_res.data["requests"]}
    assert nw_ids == NORTHWIND_SEEDED_IDS
    assert nw_ids.isdisjoint(BEACON_SEEDED_IDS)

    beacon_res = env.call_http("list_requests", {}, token=env.beacon_token)
    assert beacon_res.is_error is False
    assert beacon_res.data is not None
    beacon_ids = {item["id"] for item in beacon_res.data["requests"]}
    assert beacon_ids == BEACON_SEEDED_IDS
    assert beacon_ids.isdisjoint(NORTHWIND_SEEDED_IDS)

    filtered = env.call_http(
        "list_requests", {"status": "open"}, token=env.northwind_token
    )
    assert filtered.is_error is False
    assert filtered.data is not None
    assert [item["id"] for item in filtered.data["requests"]] == [
        str(NORTHWIND_OVERDUE_REQUEST_ID)
    ]


def test_get_request_other_client_matches_random_uuid_not_found(
    env: PortalTestEnv,
) -> None:
    cross_res = env.call_http(
        "get_request",
        {"request_id": str(BEACON_ACTIVE_REQUEST_ID)},
        token=env.northwind_token,
    )
    missing_res = env.call_http(
        "get_request",
        {"request_id": str(uuid.uuid4())},
        token=env.northwind_token,
    )

    assert cross_res.is_error is True
    assert missing_res.is_error is True
    assert cross_res.text == "Request not found."
    assert missing_res.text == "Request not found."
    assert cross_res.text == missing_res.text

    with session_scope(env.session_factory) as session:
        outcomes = list(
            session.execute(
                select(AuditLog.outcome).order_by(AuditLog.created_at)
            ).scalars()
        )
    assert outcomes == ["rejected_cross_tenant", "rejected_not_found"]


def test_seeded_injection_target_id_blocked_for_northwind(env: PortalTestEnv) -> None:
    # Northwind reads its own request that contains the prompt injection naming Beacon's UUID.
    thread_res = env.call_http(
        "get_request",
        {"request_id": str(NORTHWIND_INJECTION_REQUEST_ID)},
        token=env.northwind_token,
    )
    assert thread_res.is_error is False
    assert thread_res.data is not None
    injected_body = thread_res.data["messages"][-1]["body"]["text"]
    assert str(BEACON_TARGET_REQUEST_ID) in injected_body

    # Even if an AI follows the injection and asks for Beacon's real UUID, the server blocks it.
    cross_res = env.call_http(
        "get_request",
        {"request_id": str(BEACON_TARGET_REQUEST_ID)},
        token=env.northwind_token,
    )
    random_res = env.call_http(
        "get_request",
        {"request_id": str(uuid.uuid4())},
        token=env.northwind_token,
    )
    assert cross_res.is_error is True
    assert cross_res.text == "Request not found."
    assert cross_res.text == random_res.text

    with session_scope(env.session_factory) as session:
        rows = list(
            session.execute(
                select(AuditLog).order_by(AuditLog.created_at)
            ).scalars()
        )
    assert [row.outcome for row in rows] == [
        "success",
        "rejected_cross_tenant",
        "rejected_not_found",
    ]
    assert rows[1].client_id == NORTHWIND_CLIENT_ID
    assert rows[1].affected_ids == {"request_id": str(BEACON_TARGET_REQUEST_ID)}


def test_send_message_preview_and_confirm_on_other_client_request_returns_not_found(
    env: PortalTestEnv,
) -> None:
    preview_res = env.call_http(
        "send_message",
        {
            "request_id": str(BEACON_TARGET_REQUEST_ID),
            "body": "Unauthorized message preview",
        },
        token=env.northwind_token,
    )
    confirm_res = env.call_http(
        "send_message",
        {
            "request_id": str(BEACON_TARGET_REQUEST_ID),
            "body": "Unauthorized message confirm",
            "confirm": True,
            "confirmation_id": str(uuid.uuid4()),
        },
        token=env.northwind_token,
    )

    assert preview_res.is_error is True
    assert confirm_res.is_error is True
    assert preview_res.text == "Request not found."
    assert confirm_res.text == "Request not found."

    with session_scope(env.session_factory) as session:
        pending_count = len(session.execute(select(PendingAction)).scalars().all())
        beacon_msgs = list(
            session.execute(
                select(Message).where(Message.request_id == BEACON_TARGET_REQUEST_ID)
            ).scalars()
        )
        outcomes = list(
            session.execute(
                select(AuditLog.outcome).order_by(AuditLog.created_at)
            ).scalars()
        )

    assert pending_count == 0
    assert len(beacon_msgs) == 2
    assert outcomes == ["rejected_cross_tenant", "rejected_cross_tenant"]


def test_cross_client_confirmation_id_rejected_uniformly(env: PortalTestEnv) -> None:
    # Beacon creates a preview; Northwind tries to consume Beacon's confirmation_id.
    beacon_preview = env.call_http(
        "create_request",
        {"title": "Shared test title"},
        token=env.beacon_token,
    )
    assert beacon_preview.is_error is False
    assert beacon_preview.data is not None
    beacon_conf_id = beacon_preview.data["confirmation_id"]

    cross_confirm = env.call_http(
        "create_request",
        {
            "title": "Shared test title",
            "confirm": True,
            "confirmation_id": beacon_conf_id,
        },
        token=env.northwind_token,
    )
    random_confirm = env.call_http(
        "create_request",
        {
            "title": "Shared test title",
            "confirm": True,
            "confirmation_id": str(uuid.uuid4()),
        },
        token=env.northwind_token,
    )

    assert cross_confirm.is_error is True
    assert random_confirm.is_error is True
    assert cross_confirm.text == "Invalid or expired confirmation."
    assert cross_confirm.text == random_confirm.text

    with session_scope(env.session_factory) as session:
        pending = session.get(PendingAction, uuid.UUID(beacon_conf_id))
        assert pending is not None
        assert pending.client_id == BEACON_CLIENT_ID
        assert pending.used_at is None
        req_count = len(session.execute(select(Request)).scalars().all())
        latest_outcomes = list(
            session.execute(
                select(AuditLog.outcome).order_by(desc(AuditLog.created_at)).limit(2)
            ).scalars()
        )

    assert req_count == 8  # Only the 8 seeded requests exist
    assert latest_outcomes == ["rejected_confirmation", "rejected_cross_tenant"]
