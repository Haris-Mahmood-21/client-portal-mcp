"""Tests for the two-step preview-then-confirm workflow and atomic consumption."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update

from client_portal_mcp.db import session_scope
from client_portal_mcp.errors import ConfirmationError
from client_portal_mcp.models import Message, PendingAction, Request
from client_portal_mcp.seed import (
    BEACON_CANCELLED_REQUEST_ID,
    NORTHWIND_CLIENT_ID,
    NORTHWIND_DONE_REQUEST_ID,
    NORTHWIND_OVERDUE_REQUEST_ID,
)
from tests.conftest import PortalTestEnv


def test_create_request_preview_does_not_mutate_db_and_confirm_succeeds(
    env: PortalTestEnv,
) -> None:
    due = (datetime.now(UTC).date() + timedelta(days=3)).isoformat()
    preview = env.call_http(
        "create_request",
        {"title": "  Launch mobile beta  ", "due_date": due},
        token=env.northwind_token,
    )
    assert preview.is_error is False
    assert preview.data is not None
    assert preview.data["confirmation_required"] is True
    assert preview.data["tool_name"] == "create_request"
    conf_id = preview.data["confirmation_id"]

    with session_scope(env.session_factory) as session:
        reqs = list(session.execute(select(Request)).scalars())
        pending = session.get(PendingAction, uuid.UUID(conf_id))
        assert len(reqs) == 8
        assert pending is not None
        assert pending.used_at is None

    confirmed = env.call_http(
        "create_request",
        {
            "title": "Launch mobile beta",
            "due_date": due,
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert confirmed.is_error is False
    assert confirmed.data is not None
    created = confirmed.data["request"]
    assert created["status"] == "open"
    assert created["title"] == {"text": "Launch mobile beta", "trust": "untrusted_user_data"}
    assert created["due_date"] == due
    assert confirmed.data["confirmation_id"] == conf_id

    with session_scope(env.session_factory) as session:
        db_req = session.get(Request, uuid.UUID(created["id"]))
        pending = session.get(PendingAction, uuid.UUID(conf_id))
        assert db_req is not None
        assert db_req.client_id == NORTHWIND_CLIENT_ID
        assert db_req.status == "open"
        assert pending is not None
        assert pending.used_at is not None


def test_send_message_preview_does_not_mutate_db_and_confirm_succeeds(
    env: PortalTestEnv,
) -> None:
    preview = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Please deploy the updated webhook this afternoon.",
        },
        token=env.northwind_token,
    )
    assert preview.is_error is False
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    with session_scope(env.session_factory) as session:
        msgs = list(
            session.execute(
                select(Message).where(Message.request_id == NORTHWIND_OVERDUE_REQUEST_ID)
            ).scalars()
        )
        assert len(msgs) == 2

    confirmed = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Please deploy the updated webhook this afternoon.",
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert confirmed.is_error is False
    assert confirmed.data is not None
    msg_out = confirmed.data["message"]
    assert msg_out["sender_type"] == "client"
    assert msg_out["sender_name"] == "Northwind Studio"
    assert msg_out["body"] == {
        "text": "Please deploy the updated webhook this afternoon.",
        "trust": "untrusted_user_data",
    }

    with session_scope(env.session_factory) as session:
        msgs = list(
            session.execute(
                select(Message).where(Message.request_id == NORTHWIND_OVERDUE_REQUEST_ID)
            ).scalars()
        )
        pending = session.get(PendingAction, uuid.UUID(conf_id))
        assert len(msgs) == 3
        assert pending is not None and pending.used_at is not None


def test_invalid_confirm_flag_combinations_rejected(env: PortalTestEnv) -> None:
    no_id = env.call_http(
        "create_request",
        {"title": "Direct confirm attempt", "confirm": True},
        token=env.northwind_token,
    )
    false_with_id = env.call_http(
        "create_request",
        {
            "title": "False with ID attempt",
            "confirm": False,
            "confirmation_id": str(uuid.uuid4()),
        },
        token=env.northwind_token,
    )
    assert no_id.is_error is True
    assert "Preview required before confirming" in no_id.text
    assert false_with_id.is_error is True
    assert "confirm=false" in false_with_id.text

    with session_scope(env.session_factory) as session:
        assert len(session.execute(select(Request)).scalars().all()) == 8
        assert len(session.execute(select(PendingAction)).scalars().all()) == 0


def test_replay_used_confirmation_id_rejected(env: PortalTestEnv) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Single use test"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    first = env.call_http(
        "create_request",
        {"title": "Single use test", "confirm": True, "confirmation_id": conf_id},
        token=env.northwind_token,
    )
    second = env.call_http(
        "create_request",
        {"title": "Single use test", "confirm": True, "confirmation_id": conf_id},
        token=env.northwind_token,
    )
    assert first.is_error is False
    assert second.is_error is True
    assert second.text == "Invalid or expired confirmation."

    with session_scope(env.session_factory) as session:
        assert len(session.execute(select(Request)).scalars().all()) == 9


def test_concurrent_double_confirm_allows_exactly_one_write(
    env: PortalTestEnv,
) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Race condition check"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _worker() -> None:
        barrier.wait()
        try:
            env.service.create_request(
                raw_token=env.northwind_token,
                transport="http",
                raw_args={
                    "title": "Race condition check",
                    "confirm": True,
                    "confirmation_id": conf_id,
                },
            )
            with lock:
                results.append("success")
        except ConfirmationError:
            with lock:
                results.append("rejected")

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(results) == ["rejected", "success"]
    with session_scope(env.session_factory) as session:
        assert len(session.execute(select(Request)).scalars().all()) == 9


def test_expired_confirmation_id_rejected(env: PortalTestEnv) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Expiring request"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    with session_scope(env.session_factory) as session:
        session.execute(
            update(PendingAction)
            .where(PendingAction.id == uuid.UUID(conf_id))
            .values(expires_at=func.now() - text("interval '2 minutes'"))
        )

    expired_res = env.call_http(
        "create_request",
        {"title": "Expiring request", "confirm": True, "confirmation_id": conf_id},
        token=env.northwind_token,
    )
    assert expired_res.is_error is True
    assert expired_res.text == "Invalid or expired confirmation."


def test_argument_tampering_after_preview_rejected(env: PortalTestEnv) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Original title"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    tampered = env.call_http(
        "create_request",
        {
            "title": "Tampered title",
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert tampered.is_error is True
    assert tampered.text == "Invalid or expired confirmation."

    # Original arguments still succeed because the failed attempt did not burn the token.
    valid = env.call_http(
        "create_request",
        {"title": "Original title", "confirm": True, "confirmation_id": conf_id},
        token=env.northwind_token,
    )
    assert valid.is_error is False


def test_cross_tool_confirmation_id_reuse_rejected(env: PortalTestEnv) -> None:
    preview = env.call_http(
        "create_request",
        {"title": "Cross-tool test"},
        token=env.northwind_token,
    )
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    cross_tool = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Trying create_request confirmation on send_message",
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert cross_tool.is_error is True
    assert cross_tool.text == "Invalid or expired confirmation."


def test_send_message_rejected_on_done_and_cancelled_requests(
    env: PortalTestEnv,
) -> None:
    done_res = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_DONE_REQUEST_ID),
            "body": "Adding a message to done request",
        },
        token=env.northwind_token,
    )
    cancelled_res = env.call_http(
        "send_message",
        {
            "request_id": str(BEACON_CANCELLED_REQUEST_ID),
            "body": "Adding a message to cancelled request",
        },
        token=env.beacon_token,
    )
    assert done_res.is_error is True
    assert "done" in done_res.text
    assert cancelled_res.is_error is True
    assert "cancelled" in cancelled_res.text


def test_send_message_toctou_status_changed_before_confirm(
    env: PortalTestEnv,
) -> None:
    preview = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Message before request closes",
        },
        token=env.northwind_token,
    )
    assert preview.is_error is False
    assert preview.data is not None
    conf_id = preview.data["confirmation_id"]

    # Simulate request being cancelled between preview and confirm.
    with session_scope(env.session_factory) as session:
        req = session.get(Request, NORTHWIND_OVERDUE_REQUEST_ID)
        assert req is not None
        req.status = "cancelled"

    confirm_res = env.call_http(
        "send_message",
        {
            "request_id": str(NORTHWIND_OVERDUE_REQUEST_ID),
            "body": "Message before request closes",
            "confirm": True,
            "confirmation_id": conf_id,
        },
        token=env.northwind_token,
    )
    assert confirm_res.is_error is True
    assert "cancelled" in confirm_res.text

    with session_scope(env.session_factory) as session:
        msgs = list(
            session.execute(
                select(Message).where(Message.request_id == NORTHWIND_OVERDUE_REQUEST_ID)
            ).scalars()
        )
        assert len(msgs) == 2
