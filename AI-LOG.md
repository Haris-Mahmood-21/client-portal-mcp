# AI Log

## 2026-12-14 — Initial Plan Critical Review

- **User request:** Asked for a critical review of their initial MCP client portal plan ("Review this plan critically: weaknesses, security gaps, missing edge cases, anything that could break isolation or the confirm flow. List each point separately and say how serious you think it is. Ask me clarifying questions if something is unclear.") with explicit instructions not to write code or change their decisions yet.
- **Prior work outside this chat:** User stated they already discussed the architecture and decisions with another AI assistant (Claude) before starting here, and that the decisions are theirs (Python 3.12+, uv, official `mcp` SDK with FastMCP, Streamable HTTP + stdio, PostgreSQL 16 + SQLAlchemy 2.0 + psycopg 3 sync + Alembic, Pydantic v2, SHA-256 token hashes with constant-time compare, `confirmation_id` bound to client/tool/args hash, untrusted text framing, 6 tables, and an open question on `audit_log` design).
- **What AI produced:** A structured critical review covering 11 findings (ranked Critical to Medium), feedback on the open `audit_log` design, and 6 clarifying questions. No application code written.
- **Note:** User referenced `AGENTS.md` in the project root; that file did not exist yet, so logging instructions were read from `clockwrk-trial-ai-prompt.md`.

## 2026-12-14 — Finalized Plan (`PLAN.md`)

- **User request:** Reviewed the 11 findings and 6 clarifying questions, decided what to accept/skip/defer, and asked to write up the agreed plan as `PLAN.md` with no code yet ("Please write this up as PLAN.md, no code yet.").
- **User decisions (accepted / rejected / deferred):**
  - **Accepted:** Atomic `confirmation_id` consumption; scoping every query by `client_id` with uniform `"not found"` error parity; requiring both `confirm` and `confirmation_id`; marking request titles as untrusted data alongside messages; stricter input validation; logging rejected calls in a separate transaction; fail-closed audit logging; UUID primary keys; `due_date` optional, date-only, no past dates on create; rejecting `send_message` on `done`/`cancelled` requests; `stdio` token via `PORTAL_API_TOKEN`; MCP Inspector for testing + a real AI client for demo recording.
  - **Deferred for self-check:** Will check how the installed `mcp` SDK version handles sync DB calls before changing the sync SQLAlchemy + psycopg 3 stack; will check which real AI client works best with their setup for the demo recording.
  - **Documented as limitation only:** Accepted that a prompt-injected AI can still auto-confirm in a two-step tool flow and chose to document it as a limitation in `README.md`.
  - **Skipped:** Rate limits, composite foreign keys, and a `pending_actions` cleanup job.
- **What AI produced:** Whole file `PLAN.md` capturing the agreed architecture, 6-table schema, tool contracts, confirm flow, untrusted text framing, fail-closed audit logging, test plan, pre-implementation checks, and deferred items. No application code written.
- **Understanding / checking signals:** User made deliberate scope tradeoffs (rejecting complexity like composite FKs, rate limits, and cleanup jobs) and chose to verify the `mcp` SDK's sync execution behavior directly rather than blindly rewriting the stack.

## 2026-12-14 — Plan Tweaks & Phase 1 (Project & DB Foundation)

- **User request:** Approved `PLAN.md` with 5 tweaks ("Put Client B's real request ID in the seeded injection message, and add a test where Client A's token asks for that ID and gets 'not found'. Mark the user text inside action_preview as untrusted too. In the confirm path, re-check the request status inside the transaction (SELECT ... FOR UPDATE). Decide on rejected_cross_tenant: keep it, but only in the audit path. Add the 'choices' notes and the reply email to Phase 5, and drop GitHub Actions unless there's time.") and requested Phase 1 only, stopping for review.
- **What AI updated & produced:**
  - Updated `PLAN.md` with all 5 tweaks (Client B's real request UUID in the injection fixture + explicit isolation test, untrusted framing inside `action_preview`, `SELECT ... FOR UPDATE` request status re-check inside the confirm transaction, `rejected_cross_tenant` scoped strictly to internal audit logging, Phase 5 deliverables updated, GitHub Actions CI deferred).
  - Created Phase 1 scaffolding: `.python-version`, `.gitignore`, `.env.example`, `pyproject.toml`, `docker-compose.yml`, `docker/postgres/init-test-db.sql`.
  - Created core package files (`src/client_portal_mcp/`): `__init__.py`, `config.py`, `db.py`, `models.py` (all 6 SQLAlchemy 2.0 ORM models with UUIDv4 PKs, CHECK constraints, and indexes).
  - Created Alembic setup and initial migration: `alembic.ini`, `alembic/script.py.mako`, `alembic/env.py`, `alembic/versions/0001_initial_schema.py`.
- **Verification & issues:**
  - `uv sync --python 3.12` succeeded (installed 46 packages into `.venv`, including `mcp==2.3.0`, `sqlalchemy==2.1.10`, `alembic==1.20.1`, `psycopg==3.3.10`, `pydantic==2.14.4`, `pytest==9.2.0`, `ruff==0.17.7`).
  - `uv run ruff check src alembic`: passed (`All checks passed!`).
  - `uv run python -c "from client_portal_mcp.models import Base; print(sorted(Base.metadata.tables.keys()))"`: printed `['api_tokens', 'audit_log', 'clients', 'messages', 'pending_actions', 'requests']`.
  - `docker compose up -d --wait`: failed because the Docker daemon is not running (`unix:///Users/harry/.docker/run/docker.sock: connect: no such file or directory`), so live `alembic upgrade head`, `downgrade base`, and `alembic check` against PostgreSQL 16 could not run yet.
  - `uv run alembic upgrade head --sql` and `uv run alembic downgrade 0001_initial_schema:base --sql`: both succeeded and produced the expected PostgreSQL DDL.

## 2026-12-14 — Phase 2 (SDK Check, Core Services & Seed)

- **User request:** `"start phase 2"`
- **Pre-implementation SDK check (`mcp==2.3.0`):**
  - Inspected `mcp.server.fastmcp` and `mcp.server.mcpserver`: in `mcp==2.3.0`, `FastMCP` was renamed to `MCPServer` (`from mcp.server.mcpserver import MCPServer`).
  - Inspected `FuncMetadata.call_fn` in `mcp.server.mcpserver.utilities.func_metadata`: synchronous (`def`) tool functions are automatically offloaded to a worker thread via `anyio.to_thread.run_sync(...)`, so synchronous SQLAlchemy 2.0 + `psycopg` 3 with a short-lived `Session` per call will not block the asyncio event loop.
- **What AI produced:**
  - Created `src/client_portal_mcp/errors.py` (typed domain errors with external messages and internal `audit_outcome` classification, including internal-only `CrossTenantAccessError` -> `rejected_cross_tenant`).
  - Created `src/client_portal_mcp/auth.py` (high-entropy `cp_<prefix>_<secret>` token generation, prefix lookup + `hmac.compare_digest` SHA-256 verification, revocation/expiry checks, HTTP Bearer extraction, isolated `PORTAL_API_TOKEN` helper for `stdio`).
  - Created `src/client_portal_mcp/schemas.py` (strict Pydantic v2 input/output models with `extra="forbid"`, null-byte/whitespace/length/strict-UUID/strict-`YYYY-MM-DD`/non-past `due_date` validation, `UntrustedText` wrappers on titles, bodies, and `action_preview`).
  - Created `src/client_portal_mcp/confirm.py` (`(confirm, confirmation_id)` combination validation, canonical post-validation `args_hash`, `pending_actions` creation, and atomic conditional `UPDATE ... RETURNING` consumption).
  - Created `src/client_portal_mcp/audit.py` (recursive sensitive-key redaction, null-byte stripping, size capping with truncation flags, same-transaction `record_audit_in_session`, and independent-transaction `record_audit_isolated`).
  - Created `src/client_portal_mcp/service.py` (`PortalService` implementing `list_requests`, `get_request`, `create_request`, and `send_message` with mandatory `client_id` SQL scoping, `SELECT ... FOR UPDATE` request status re-check during `send_message` confirm, fail-closed audit writes, and isolated rejection audit logging).
  - Created `src/client_portal_mcp/seed.py` (idempotent seed script creating Northwind Studio and Beacon Labs workspaces with 4 requests each, a prompt-injection message embedding Beacon Labs' `22222222-bbbb-4222-8222-000000000001`, and hashed `dev-primary` tokens).
- **Bugs & fixes during Phase 2:**
  - `uv run ruff check src alembic` flagged 3 `E501` line-length violations (`confirm.py`, `schemas.py`, `service.py`); wrapped the lines and re-ran `ruff`.
- **Verification results:**
  - `uv run ruff check src alembic`: passed (`All checks passed!`).
  - Phase 2 Python smoke checks (token generation/extraction, strict Pydantic rejections, canonical `args_hash`, audit redaction/truncation, injection fixture check): passed.
  - `docker compose up -d --wait`: Postgres 16 container started and became healthy.
  - `uv run alembic upgrade head` (`client_portal` and `client_portal_test`), `downgrade base` + `upgrade head`, and `uv run alembic check`: all passed (`No new upgrade operations detected.`).
  - `uv run python -m client_portal_mcp.seed` run twice: first run created both workspaces, 8 requests, messages, and generated `dev-primary` tokens; second run preserved existing tokens cleanly (idempotent).

## 2026-12-14 — Git Initialization & Initial Commits

- **User request:** Asked to run `git init`, verify `.env`, `.venv`, and token files are ignored (`git status`, `git check-ignore`), check tracked files for strings starting with `"cp_"`, and create three ordered commits without pushing (`plan, AI note and AI-LOG.md`; `Phase 1: project setup, models and initial migration`; `Phase 2: core services, auth, confirm flow, audit and seed`).
- **What AI did:** Updated `.gitignore` to also ignore `.env.*` (with `!.env.example`), initialized the git repo on branch `main`, checked ignore rules and scanned for `cp_` tokens (none found — only placeholder examples in `PLAN.md`/`AI-LOG.md` and `mcp_types` in `uv.lock`), and created the three requested commits locally.
- **Understanding / checking signals:** User proactively checked `.gitignore` coverage and searched for leaked `cp_` API tokens before committing and pushing.

## 2026-12-14 — Phase 3 (MCP Server & Transports)

- **User request:** `"start phase 3"`
- **SDK inspection findings (`mcp==2.3.0`):**
  - `MCPServer` uses `ArgModelBase` (which defaults to `extra="ignore"`) and `Tool.run` strips/validates arguments before invoking `@mcp.tool` callbacks.
  - Subclassing `MCPServer` (`PortalMCPServer`) and overriding `call_tool` preserves raw unstripped arguments (so Pydantic `extra="forbid"` rejects and audits injected fields like `client_id`), enforces transport-isolated token extraction (`Authorization: Bearer` header for HTTP vs `PORTAL_API_TOKEN` for `stdio`), offloads synchronous `PortalService` calls via `anyio.to_thread.run_sync(...)`, audits unknown tool calls, and still runs through `ServerRunner`'s native init gate and protocol-version serialization.
  - In `mcp==2.3.0`, `streamable_http_client(...)` yields a 2-tuple `(read_stream, write_stream)` (updated the scratch verification script after hitting a `ValueError` unpacking 3 values).
- **What AI produced:**
  - Updated `PLAN.md` (documented `mcp==2.3.0` `MCPServer` rename and verified sync worker-thread offloading).
  - Updated `pyproject.toml` (added `client-portal-mcp = "client_portal_mcp.server:main"` script entrypoint) and ran `uv sync --offline`.
  - Created `src/client_portal_mcp/server.py` (`PortalMCPServer`, `create_mcp_server`, `create_streamable_http_app` with `CORSMiddleware` for localhost/127.0.0.1 and `stateless_http=True` default, plus `main()` supporting `--transport http|stdio`, `--host`, `--port`, `--stateful`, `--json-response`).
- **Verification results (against `client_portal_test`, leaving seeded `client_portal` clean):**
  - `.venv/bin/ruff check src alembic`: passed (`All checks passed!`).
  - `.venv/bin/client-portal-mcp --help`: passed.
  - Streamable HTTP (`httpx2.ASGITransport` + `streamable_http_client`) and `stdio` (`stdio_client` subprocess) smoke verification: passed all checks (`tools/list`, unauthenticated HTTP rejection even with `PORTAL_API_TOKEN` set, Northwind `list_requests`, cross-tenant `get_request` on `BEACON_TARGET_REQUEST_ID` returning `"Request not found."`, extra `client_id` rejection, preview -> confirm `create_request`, and `stdio` `list_requests`), with `audit_log` recording `['rejected_auth', 'success', 'rejected_cross_tenant', 'rejected_validation', 'preview', 'success', 'success']`.

## 2026-12-15 — Commit Phase 3 & Phase 4 (Automated Test Suite)

- **User request:** `"commit phase 3 and start phase 4"`
- **Git actions:** Committed Phase 3 locally (`a1105e2` — `Phase 3: MCP server, Streamable HTTP and stdio transports`, staging `AI-LOG.md`, `PLAN.md`, `pyproject.toml`, `src/client_portal_mcp/server.py`); did not push.
- **What AI produced (Phase 4):**
  - Created `tests/__init__.py` and `tests/conftest.py` (isolated `client_portal_test` DB guard, Alembic `upgrade head`, per-test `TRUNCATE ... CASCADE` + `seed_database`, real Streamable HTTP ASGI + `stdio` subprocess helpers).
  - Created `tests/test_isolation.py` (5 tests: scoped `list_requests`, cross-tenant `get_request` vs random UUID error parity, seeded injection target UUID `22222222-bbbb-4222-8222-000000000001` blocked for Northwind, cross-tenant `send_message` preview & confirm, cross-client `confirmation_id` uniform rejection).
  - Created `tests/test_confirm.py` (10 tests: preview non-mutation + confirm success for `create_request` and `send_message`, invalid `(confirm, confirmation_id)` combos, replay rejection, threaded `Barrier(2)` concurrent double-confirm race test, expired `confirmation_id`, argument tampering, cross-tool reuse, closed `done`/`cancelled` rejection, and `SELECT ... FOR UPDATE` TOCTOU status change before confirm).
  - Created `tests/test_validation.py` (30 tests incl. parametrized cases: missing/malformed/unknown/revoked/expired auth, HTTP ignoring `PORTAL_API_TOKEN`, `stdio` valid & missing auth, bad inputs across all 4 tools, unknown tool auditing, and reading historical overdue seeded requests).
  - Created `tests/test_untrusted.py` (4 tests: `untrusted_user_data` framing on `list_requests`, `get_request`, `action_preview`, seeded prompt injection returned safely as data, tool descriptions).
  - Created `tests/test_audit.py` (4 tests: all audit outcomes + preview-to-confirm linking, secret-key redaction & zero raw token leakage, `input_truncated`/`result_truncated` flags, and fail-closed rollback on simulated audit write failure).
  - Added `path_separator = os` to `alembic.ini` to remove Alembic's `DeprecationWarning`.
- **Bugs & test issues found and fixed:**
  - `pytest` collection initially failed with `ModuleNotFoundError: No module named 'tests'`; fixed by adding `tests/__init__.py`.
  - `ruff` flagged 3 `SIM117` nested `with` blocks in `tests/conftest.py` and 5 `I001` import-sorting issues; fixed and verified clean.
  - `test_expired_confirmation_id_rejected` failed once on the first full run (then passed on re-runs), caused by comparing host `datetime.now(UTC) - 2m` against Postgres `func.now()` inside Docker Desktop; updated the test to backdate via SQL `func.now() - text("interval '2 minutes'")` for clock-skew immunity.
- **Verification results:**
  - `.venv/bin/ruff check src tests alembic`: passed (`All checks passed!`).
  - `.venv/bin/pytest -v`: **53 passed in 4.93s** (0 warnings, 0 failures).

## 2026-12-15 — Commit Phase 4

- **User request:** `"commit phase 4 and do not start phase 5 yet."`
- **What AI did:** Staged `alembic.ini`, `AI-LOG.md`, and `tests/` and committed Phase 4 locally without pushing or starting Phase 5.

## 2026-12-15 — Phase 5 (`README.md`, Demo Script & Reply Email Draft)

- **User request:** `"lets start with phase 5"`
- **What AI produced:**
  - Created `README.md` covering quick start, Streamable HTTP & `stdio` usage, MCP Inspector and AI client connection examples, full 4-tool reference, seeded workspaces & prompt-injection fixture UUIDs, 6-table schema, design choices & security tradeoffs ("choices" notes + honest two-step auto-confirm limitation), and test/lint instructions.
  - Intentionally held `AI-REPORT.md` until the user explicitly triggers `"final report"` per `clockwrk-trial-ai-prompt.md`.
- **Verification results:**
  - `grep -n "cp_" README.md`: only the placeholder format string `cp_<12-hex>_<secret>` (no real tokens).
  - `.venv/bin/ruff check src tests alembic`: passed (`All checks passed!`).

## 2026-12-15 — Final Report (`AI-REPORT.md`)

- **User request:** `"final report"`
- **What AI produced:** Whole file `AI-REPORT.md` covering all 6 required sections from `clockwrk-trial-ai-prompt.md` (understanding of the project, how the candidate works with real quotes, debugging record, checking/verification record, AI vs. candidate code share per area, and work outside this chat).
