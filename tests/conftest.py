"""Pytest fixtures for isolated PostgreSQL testing over real Streamable HTTP and stdio."""

import json
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from alembic import command
from alembic.config import Config
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from client_portal_mcp.config import Settings
from client_portal_mcp.db import create_db_engine, create_session_factory, session_scope
from client_portal_mcp.seed import SeedResult, seed_database
from client_portal_mcp.server import create_streamable_http_app
from client_portal_mcp.service import PortalService

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class ToolCallResponse:
    """Parsed MCP CallToolResult returned to a client."""

    is_error: bool
    text: str
    data: dict[str, Any] | None


class PortalTestEnv:
    """Isolated test environment with seeded DB and HTTP/stdio MCP client helpers."""

    def __init__(
        self,
        *,
        engine: Engine,
        session_factory: sessionmaker[Session],
        service: PortalService,
        seed_result: SeedResult,
        test_database_url: str,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.service = service
        self.seed_result = seed_result
        self.northwind_token = seed_result.tokens_by_slug["northwind-studio"]
        self.beacon_token = seed_result.tokens_by_slug["beacon-labs"]
        self.test_database_url = test_database_url

    def call_http(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        service: PortalService | None = None,
    ) -> ToolCallResponse:
        """Execute a real MCP tools/call over Streamable HTTP ASGI."""
        req_headers = dict(headers) if headers is not None else {}
        if token is not None and "Authorization" not in req_headers:
            req_headers["Authorization"] = f"Bearer {token}"

        app = create_streamable_http_app(service or self.service, host="127.0.0.1")

        async def _run() -> ToolCallResponse:
            async with (
                app.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                    headers=req_headers,
                ) as http_client,
                streamable_http_client(
                    "http://127.0.0.1:8000/mcp", http_client=http_client
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                res = await session.call_tool(tool_name, arguments)
                raw_text = res.content[0].text if res.content else ""
                parsed: dict[str, Any] | None = None
                if not res.is_error and raw_text:
                    parsed = json.loads(raw_text)
                return ToolCallResponse(
                    is_error=res.is_error,
                    text=raw_text,
                    data=parsed,
                )

        return anyio.run(_run)

    def list_http_tools(self, *, token: str | None = None) -> list[Any]:
        """Execute MCP tools/list over Streamable HTTP ASGI."""
        req_headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        app = create_streamable_http_app(self.service, host="127.0.0.1")

        async def _run() -> list[Any]:
            async with (
                app.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                    headers=req_headers,
                ) as http_client,
                streamable_http_client(
                    "http://127.0.0.1:8000/mcp", http_client=http_client
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                tools_res = await session.list_tools()
                return list(tools_res.tools)

        return anyio.run(_run)

    def call_stdio(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        token: str | None,
    ) -> tuple[list[Any], ToolCallResponse]:
        """Spawn the server over stdio and execute list_tools + call_tool."""
        proc_env = dict(os.environ)
        proc_env["DATABASE_URL"] = self.test_database_url
        if token is not None:
            proc_env["PORTAL_API_TOKEN"] = token
        else:
            proc_env.pop("PORTAL_API_TOKEN", None)

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "client_portal_mcp.server", "--transport", "stdio"],
            env=proc_env,
        )

        async def _run() -> tuple[list[Any], ToolCallResponse]:
            async with (
                stdio_client(params) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                tools_res = await session.list_tools()
                res = await session.call_tool(tool_name, arguments)
                raw_text = res.content[0].text if res.content else ""
                parsed: dict[str, Any] | None = None
                if not res.is_error and raw_text:
                    parsed = json.loads(raw_text)
                return list(tools_res.tools), ToolCallResponse(
                    is_error=res.is_error,
                    text=raw_text,
                    data=parsed,
                )

        return anyio.run(_run)


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    """Migrate and provide a PostgreSQL engine pointing strictly at client_portal_test."""
    settings = Settings()
    assert settings.test_database_url != settings.database_url, (
        "TEST_DATABASE_URL must be distinct from DATABASE_URL"
    )
    assert "test" in settings.test_database_url.lower(), (
        "TEST_DATABASE_URL must point to a dedicated test database"
    )

    alembic_cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    previous_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = settings.test_database_url
    try:
        command.upgrade(alembic_cfg, "head")
    finally:
        if previous_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_db_url

    engine = create_db_engine(settings.test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def env(test_engine: Engine) -> PortalTestEnv:
    """Reset all tables and seed two fresh workspaces before each test."""
    settings = Settings()
    session_factory = create_session_factory(test_engine)
    with session_scope(session_factory) as session:
        session.execute(
            text(
                "TRUNCATE TABLE audit_log, pending_actions, messages, "
                "requests, api_tokens, clients RESTART IDENTITY CASCADE"
            )
        )
    with session_scope(session_factory) as session:
        seed_result = seed_database(session)

    service = PortalService(
        session_factory,
        confirmation_ttl_seconds=settings.confirmation_ttl_seconds,
        audit_max_text_chars=settings.audit_max_text_chars,
    )
    return PortalTestEnv(
        engine=test_engine,
        session_factory=session_factory,
        service=service,
        seed_result=seed_result,
        test_database_url=settings.test_database_url,
    )
