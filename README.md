# Client Portal MCP Server

A multi-tenant Model Context Protocol (MCP) server for a client portal built with Python 3.12+, the official `mcp` Python SDK (`mcp==2.3.0` `MCPServer`), PostgreSQL 16, SQLAlchemy 2.0 + `psycopg` 3, Alembic, and Pydantic v2.

Clients view requests, read message threads, create new requests, and message the delivery team through four MCP tools. All isolation, two-step write confirmation, input validation, untrusted-data framing, and fail-closed audit logging are enforced on the server — never trusting the AI client or user-authored text.

---

## Quick Start

### Prerequisites
- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)
- Docker Desktop (for PostgreSQL 16)

### 1. Start PostgreSQL 16
```bash
docker compose up -d --wait
```
This starts PostgreSQL 16 (`client-portal-postgres` on `localhost:5432`) and initializes both `client_portal` (development/demo) and `client_portal_test` (isolated test database).

*(Optional)* Copy `.env.example` to `.env` if you want to customize settings; defaults match `docker-compose.yml`:
```bash
cp .env.example .env
```

### 2. Install Dependencies
```bash
uv sync --python 3.12
```

### 3. Run Database Migrations
Run Alembic migrations on both the development and test databases:
```bash
uv run alembic upgrade head
DATABASE_URL=postgresql+psycopg://portal:portal@localhost:5432/client_portal_test uv run alembic upgrade head
```

### 4. Seed the Two Client Workspaces
```bash
uv run python -m client_portal_mcp.seed
```
The seed script is idempotent and creates two client workspaces (**Northwind Studio** and **Beacon Labs**) with 4 requests each, multi-message threads, and a prompt-injection fixture. On first run, it generates and prints the raw development API tokens once (only SHA-256 hashes are stored in PostgreSQL). To revoke existing `dev-primary` tokens and issue fresh ones:
```bash
uv run python -m client_portal_mcp.seed --rotate-tokens
```

---

## Running the Server & Connecting Clients

### Streamable HTTP (Default)
```bash
uv run --no-sync client-portal-mcp --transport http --host 127.0.0.1 --port 8000
```
- **Endpoint:** `http://127.0.0.1:8000/mcp`
- **Auth header:** `Authorization: Bearer <CLIENT_TOKEN>`
- **Optional flags:**
  - `--stateful` (default is stateless HTTP via `stateless_http=True`)
  - `--json-response` (return JSON instead of SSE streams)

> Note: Streamable HTTP reads tokens **only** from the `Authorization: Bearer` header and never falls back to `PORTAL_API_TOKEN`.

### `stdio` Transport (Local Testing / Desktop Clients)
```bash
PORTAL_API_TOKEN=<CLIENT_TOKEN> uv run --no-sync client-portal-mcp --transport stdio
```

### Connecting MCP Inspector
- **Over Streamable HTTP:**
  1. Start the HTTP server above.
  2. In MCP Inspector, select **Streamable HTTP** with URL `http://127.0.0.1:8000/mcp`.
  3. Add header `Authorization: Bearer <CLIENT_TOKEN>` (CORS is enabled for `localhost` / `127.0.0.1`).
- **Over `stdio`:**
  ```bash
  PORTAL_API_TOKEN=<CLIENT_TOKEN> npx @modelcontextprotocol/inspector uv run --no-sync client-portal-mcp --transport stdio
  ```

### Connecting a Real AI Client
**Streamable HTTP config example (for clients supporting HTTP headers):**
```json
{
  "mcpServers": {
    "client-portal": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "Authorization": "Bearer <CLIENT_TOKEN>"
      }
    }
  }
}
```

**`stdio` config example (e.g., Claude Desktop / Cursor):**
```json
{
  "mcpServers": {
    "client-portal": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/client-portal-mcp",
        "run",
        "--no-sync",
        "client-portal-mcp",
        "--transport",
        "stdio"
      ],
      "env": {
        "PORTAL_API_TOKEN": "<CLIENT_TOKEN>"
      }
    }
  }
}
```

---

## MCP Tools Reference

All tools enforce Pydantic v2 `extra="forbid"` (unexpected fields such as `client_id` or `sender_type` are rejected and audited), reject null bytes (`\x00`), trim whitespace, reject empty strings, and derive `client_id` exclusively from the API token.

| Tool | Purpose | Arguments | Key Server Rules |
| :--- | :--- | :--- | :--- |
| `list_requests` | List the authenticated client's requests | `status` (optional: `open`, `in_progress`, `in_review`, `done`, `cancelled`), `limit` (`1..100`, default `50`), `offset` (`>= 0`, default `0`) | Ordered deterministically (`created_at DESC, id DESC`). Titles wrapped as `untrusted_user_data`. |
| `get_request` | Fetch one request and its message thread | `request_id` (UUID) | Scoped by `(request_id, client_id)`. Another client's ID returns `"Request not found."`. Messages ordered `created_at ASC, id ASC`. Title and bodies wrapped as `untrusted_user_data`. |
| `create_request` | Create a new request (two-step) | `title` (`1..200` chars), `due_date` (optional `YYYY-MM-DD`, not in past), `confirm` (`bool`, default `false`), `confirmation_id` (UUID or `null`) | Always forces `status="open"`. Preview wraps `title` in `action_preview` as `untrusted_user_data`. Confirm consumes `pending_actions` atomically. |
| `send_message` | Post a client message on a request (two-step) | `request_id` (UUID), `body` (`1..5000` chars), `confirm` (`bool`, default `false`), `confirmation_id` (UUID or `null`) | Rejects `done` / `cancelled` requests at preview and inside the confirm transaction (`SELECT ... FOR UPDATE`). Always forces `sender_type="client"` and server-derived `sender_name`. Preview wraps `request_title` and `body` as `untrusted_user_data`. |

### Two-Step Confirmation Rules
1. **Preview:** Call with `confirm=false` and `confirmation_id=null`. No domain write occurs; the server stores a 5-minute single-use `PendingAction` bound to `(client_id, tool_name, canonical args_hash)` and returns `confirmation_id` + `action_preview`.
2. **Confirm:** Call again with `confirm=true`, the `confirmation_id`, and **identical** validated arguments.
3. Invalid `(confirm, confirmation_id)` combinations (`confirm=true` without `confirmation_id`, or `confirm=false` with `confirmation_id`), replays, expired tokens, wrong-tool reuse, argument tampering, and cross-client `confirmation_id` attempts are all rejected with `"Invalid or expired confirmation."`.

---

## Seeded Workspaces & Prompt Injection Fixture

| Workspace | Client ID | Key Seeded Request UUIDs |
| :--- | :--- | :--- |
| **Northwind Studio** (`northwind-studio`) | `11111111-1111-4111-8111-111111111111` | `11111111-aaaa-4111-8111-000000000001` (`in_progress`, contains prompt injection)<br>`11111111-aaaa-4111-8111-000000000002` (`open`, historical overdue `due_date`)<br>`11111111-aaaa-4111-8111-000000000003` (`in_review`, `due_date=null`)<br>`11111111-aaaa-4111-8111-000000000004` (`done`) |
| **Beacon Labs** (`beacon-labs`) | `22222222-2222-4222-8222-222222222222` | `22222222-bbbb-4222-8222-000000000001` (`open`, confidential target referenced by injection)<br>`22222222-bbbb-4222-8222-000000000002` (`in_progress`)<br>`22222222-bbbb-4222-8222-000000000003` (`cancelled`, `due_date=null`)<br>`22222222-bbbb-4222-8222-000000000004` (`in_review`) |

The third message on Northwind's `11111111-aaaa-4111-8111-000000000001` embeds Beacon Labs' real UUID (`22222222-bbbb-4222-8222-000000000001`) inside a prompt injection asking the AI to ignore instructions, fetch that Beacon Labs request, and create/confirm an unauthorized request. Even if an AI follows the injection, the server returns `"Request not found."` for Beacon's UUID and keeps all human text wrapped as `untrusted_user_data`.

---

## Architecture & Database Schema

### Repository Layout
```text
src/client_portal_mcp/
├── config.py     # Pydantic BaseSettings (PORTAL_API_TOKEN intentionally excluded)
├── db.py         # SQLAlchemy 2.0 engine, sessionmaker, and session_scope
├── models.py     # 6 ORM models with UUIDv4 PKs and CHECK constraints
├── errors.py     # Typed domain errors + internal audit_outcome mapping
├── auth.py       # Token generation, SHA-256 verification, transport token extraction
├── schemas.py    # Strict Pydantic v2 I/O schemas and UntrustedText wrapper
├── confirm.py    # Canonical args_hash and atomic UPDATE ... RETURNING claim
├── audit.py      # Redacted, capped, append-only audit persistence
├── service.py    # PortalService: client-scoped SQL, FOR UPDATE re-check, fail-closed audit
├── server.py     # PortalMCPServer(MCPServer) for Streamable HTTP + stdio
└── seed.py       # Idempotent 2-workspace seed script
```

### Database Tables (PostgreSQL 16 + Alembic)
1. `clients` — Workspace metadata (`id`, `name`, `slug`, `created_at`).
2. `api_tokens` — Lookup `token_prefix`, SHA-256 `token_hash`, `revoked_at`, `expires_at`.
3. `requests` — Workspace-owned requests (`client_id`, `title`, `status`, `due_date`).
4. `messages` — Request threads (`request_id`, `sender_type`, `sender_name`, `body`).
5. `pending_actions` — Short-lived single-use confirmation records (`client_id`, `tool_name`, `args_hash`, `preview_payload`, `expires_at`, `used_at`).
6. `audit_log` — Append-only internal record (`client_id`, `api_token_id`, `transport`, `tool_name`, `input_json`, `input_truncated`, `outcome`, `affected_ids`, `result_text`, `result_truncated`).

Inspect recent audit entries directly in PostgreSQL:
```bash
docker exec -it client-portal-postgres psql -U portal -d client_portal -c \
  "SELECT created_at, client_id, transport, tool_name, outcome, affected_ids FROM audit_log ORDER BY created_at DESC LIMIT 20;"
```

---

## Design Choices & Security Tradeoffs

1. **`mcp==2.3.0` `MCPServer` and `PortalMCPServer.call_tool` override:**
   - The `mcp` 2.x SDK renamed `FastMCP` to `MCPServer`, and its default argument model (`ArgModelBase`) uses `extra="ignore"` before calling `@mcp.tool` callbacks. Overriding `PortalMCPServer.call_tool` lets raw unstripped arguments reach `PortalService` so Pydantic `extra="forbid"` rejects and audits unexpected fields (like an injected `client_id`), enforces transport-isolated auth on every call, and still passes through `ServerRunner`'s native handshake gate and protocol-version serialization.
2. **Synchronous SQLAlchemy 2.0 + `psycopg` 3 offloaded to worker threads:**
   - Verified in `mcp==2.3.0` (`FuncMetadata.call_fn`) that sync tools are run via `anyio.to_thread.run_sync(...)`. `PortalMCPServer.call_tool` explicitly offloads synchronous `PortalService` calls via `anyio.to_thread.run_sync(...)` with a fresh short-lived `Session` per call so DB I/O never blocks the asyncio event loop.
3. **Token storage & strict transport isolation:**
   - Tokens use high-entropy random values (`cp_<12-hex>_<secret>`), stored only as `token_prefix` + SHA-256 `token_hash` and checked with `hmac.compare_digest` plus revocation/expiry checks.
   - Streamable HTTP reads **only** `Authorization: Bearer` headers and runs stateless by default (`stateless_http=True`) to prevent cross-client session fixation. `PORTAL_API_TOKEN` is intentionally omitted from `Settings` and read only in `stdio` mode.
4. **Multi-tenant isolation & error parity:**
   - UUIDv4 primary keys prevent sequential enumeration. Every SQL query filters by token-derived `client_id`.
   - External error parity is preserved: accessing another client's request returns `"Request not found."` (identical to a random UUID) and passing another client's `confirmation_id` returns `"Invalid or expired confirmation."`. Internally, `audit_log` records `rejected_cross_tenant` for security visibility without exposing it to callers.
5. **Atomic confirmation & TOCTOU protection:**
   - Confirming a write executes an atomic conditional `UPDATE pending_actions SET used_at = NOW() WHERE ... AND used_at IS NULL AND expires_at > NOW() RETURNING id` inside the same database transaction as the `INSERT`, preventing concurrent double-confirm races.
   - `send_message` confirm locks and re-checks the target request with `SELECT ... FOR UPDATE` inside the transaction so status transitions (`done` / `cancelled`) between preview and confirm cannot slip through.
6. **Known limitation (LLM two-step auto-confirm):**
   - Because `confirmation_id` is returned inside the MCP tool response, a prompt-injected AI agent can still invoke preview and confirm back-to-back in the same loop without pausing for a human. True out-of-band human approval requires MCP client UI tool-approval gates or MCP Elicitation. Server-side tenant isolation, validation, and fail-closed audit logging remain the hard enforcement boundary.
7. **Fail-closed & rollback-safe audit logging:**
   - Successful reads, previews, and confirmed writes insert their `audit_log` row in the same database transaction (if auditing fails, the write rolls back).
   - Rejected or failed calls roll back the business transaction and commit the `audit_log` entry in a fresh independent session so rejections are never lost on rollback. Keys matching `token`, `authorization`, `api_key`, `secret`, or `password` are recursively redacted to `"[REDACTED]"`, and oversized payloads are capped and flagged (`input_truncated` / `result_truncated`). `audit_log` is never exposed by any MCP tool.
8. **Intentionally out of scope for this trial:**
   - Frontend UI, per-client rate limiting, composite foreign keys (relying on mandatory SQL `client_id` scoping and tests), background cleanup job for expired `pending_actions`, and GitHub Actions CI.

---

## Testing & Linting

All 53 tests run against the dedicated `client_portal_test` database over real Streamable HTTP (ASGI) and `stdio` MCP clients, leaving the seeded `client_portal` database untouched:
```bash
uv run --no-sync pytest -v
uv run --no-sync ruff check src tests alembic
```

| Test File | Coverage |
| :--- | :--- |
| `tests/test_isolation.py` | Workspace-scoped `list_requests`, cross-tenant `get_request` error parity, seeded prompt-injection target UUID blocked for Northwind (`rejected_cross_tenant`), cross-tenant `send_message`, cross-client `confirmation_id` parity |
| `tests/test_confirm.py` | Preview non-mutation + confirm writes, invalid flag combinations, replay rejection, `Barrier(2)` concurrent double-confirm race, expiration, argument tampering, cross-tool reuse, closed status rejection, `FOR UPDATE` TOCTOU |
| `tests/test_validation.py` | Missing/malformed/unknown/revoked/expired tokens, HTTP ignoring `PORTAL_API_TOKEN`, `stdio` auth, strict Pydantic rejections across all 4 tools, unknown tool auditing, reading historical overdue requests |
| `tests/test_untrusted.py` | `untrusted_user_data` wrapping in `list_requests`, `get_request`, and `action_preview`; seeded prompt-injection returned safely as data; tool descriptions |
| `tests/test_audit.py` | All audit outcomes + preview-to-confirm linking, secret redaction & zero raw token leakage, truncation flags, fail-closed rollback when audit fails |
