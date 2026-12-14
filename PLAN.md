# Client Portal MCP Server — Implementation Plan

## 1. Overview & Goals

Build a Python MCP server for a multi-tenant client portal where clients view/create requests and message the team. The server enforces all security, isolation, confirmation, validation, and audit rules — never trusting the AI client or user-authored text.

Core requirements:
- PostgreSQL database with two seeded client workspaces, each containing multiple requests and message threads (including one realistic prompt-injection message).
- Four MCP tools: `list_requests`, `get_request`, `create_request`, `send_message`.
- Strict client isolation derived from per-client API tokens; accessing another client's ID returns `"not found"`.
- Two-step preview-then-confirm workflow for write tools (`create_request`, `send_message`).
- Server-side input validation with clear, safe error messages.
- Untrusted human-authored text clearly marked as data, not instructions.
- Append-only audit log of every tool call (including rejected calls), fail-closed, never logging tokens.
- Automated tests covering isolation, confirmation flow, validation, and audit logging.
- Deliverables: `README.md`, `AI-LOG.md`, `AI-REPORT.md`, and a short screen recording using a real AI client.

---

## 2. Tech Stack & Planned Layout

- **Python:** 3.12+, managed with `uv`
- **MCP:** Official `mcp` Python SDK (`mcp==2.3.0` `MCPServer`, renamed from `FastMCP` in v2)
- **Transports:** Streamable HTTP (primary, token in HTTP header) + `stdio` (local testing, token via `PORTAL_API_TOKEN`)
- **Database:** PostgreSQL 16 via `docker-compose.yml`
- **ORM / Migrations:** SQLAlchemy 2.0 + `psycopg` 3 (sync) + Alembic
- **Validation:** Pydantic v2
- **Quality / CI:** `pytest`, `ruff`
- **No frontend**

Planned repository layout (once implementation starts):
```text
client-portal-mcp/
├── docker-compose.yml
├── pyproject.toml
├── alembic.ini
├── alembic/
│   └── versions/
├── src/client_portal_mcp/
│   ├── config.py          # Settings (DB URL, transport, confirm TTL, etc.)
│   ├── db.py              # Engine, SessionLocal factory, transaction helpers
│   ├── models.py          # SQLAlchemy 2.0 ORM models (6 tables)
│   ├── auth.py            # Token hashing, prefix lookup + constant-time verify, transport auth
│   ├── schemas.py         # Pydantic v2 input/output models (extra="forbid")
│   ├── audit.py           # Audit logging (same-tx for success, separate-tx for rejections, redaction)
│   ├── confirm.py         # Canonical args_hash, preview creation, atomic consumption
│   ├── service.py         # Scoped domain operations (every query filtered by client_id)
│   ├── server.py          # FastMCP registration, error boundary, HTTP + stdio entrypoints
│   └── seed.py            # Idempotent seed script (2 workspaces + prompt injection fixture)
├── tests/
│   ├── conftest.py        # Isolated test DB setup/reset + MCP client fixtures
│   ├── test_isolation.py
│   ├── test_confirm.py
│   ├── test_validation.py
│   ├── test_untrusted.py
│   └── test_audit.py
├── PLAN.md
├── README.md
├── AI-LOG.md
└── AI-REPORT.md
```

---

## 3. Database Schema (PostgreSQL 16 + Alembic)

All primary keys use UUIDv4 (`UUID`). Standard single-column foreign keys (composite FKs intentionally omitted for scope).

### `clients`
- `id`: `UUID` PK
- `name`: `TEXT NOT NULL`
- `slug`: `TEXT NOT NULL UNIQUE`
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`

### `api_tokens`
- `id`: `UUID` PK
- `client_id`: `UUID NOT NULL REFERENCES clients(id)`
- `token_prefix`: `TEXT NOT NULL` (short non-secret lookup prefix, e.g. first 8–12 chars after a static prefix)
- `token_hash`: `TEXT NOT NULL UNIQUE` (SHA-256 hex digest of the raw high-entropy token)
- `label`: `TEXT NOT NULL`
- `expires_at`: `TIMESTAMPTZ NULL`
- `revoked_at`: `TIMESTAMPTZ NULL`
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- Index: `(token_prefix)`, `(client_id)`

### `requests`
- `id`: `UUID` PK
- `client_id`: `UUID NOT NULL REFERENCES clients(id)`
- `title`: `TEXT NOT NULL` (`CHECK (length(trim(title)) > 0)`)
- `status`: `TEXT NOT NULL DEFAULT 'open'` (`CHECK (status IN ('open', 'in_progress', 'in_review', 'done', 'cancelled'))`)
- `due_date`: `DATE NULL`
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- `updated_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- Indexes: `(client_id, status)`, `(client_id, created_at DESC, id DESC)`

### `messages`
- `id`: `UUID` PK
- `request_id`: `UUID NOT NULL REFERENCES requests(id)`
- `sender_type`: `TEXT NOT NULL` (`CHECK (sender_type IN ('client', 'team'))`)
- `sender_name`: `TEXT NOT NULL`
- `body`: `TEXT NOT NULL` (`CHECK (length(trim(body)) > 0)`)
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- Index: `(request_id, created_at ASC, id ASC)`

### `pending_actions`
- `id`: `UUID` PK (cryptographically random UUIDv4 used as `confirmation_id`)
- `client_id`: `UUID NOT NULL REFERENCES clients(id)`
- `tool_name`: `TEXT NOT NULL` (`CHECK (tool_name IN ('create_request', 'send_message'))`)
- `args_hash`: `TEXT NOT NULL` (SHA-256 hex digest of canonical post-validation JSON arguments)
- `preview_payload`: `JSONB NOT NULL`
- `expires_at`: `TIMESTAMPTZ NOT NULL` (short TTL, e.g., 5 minutes)
- `used_at`: `TIMESTAMPTZ NULL`
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- Index: `(client_id, expires_at)`

### `audit_log`
- `id`: `UUID` PK
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`
- `client_id`: `UUID NULL REFERENCES clients(id)` (nullable to log unauthenticated/invalid-token calls)
- `api_token_id`: `UUID NULL REFERENCES api_tokens(id)` (nullable; never stores raw token or token hash)
- `transport`: `TEXT NOT NULL` (`CHECK (transport IN ('http', 'stdio'))`)
- `tool_name`: `TEXT NOT NULL`
- `input_json`: `JSONB NOT NULL` (secret keys redacted, size-capped)
- `input_truncated`: `BOOLEAN NOT NULL DEFAULT false`
- `outcome`: `TEXT NOT NULL` (`success`, `preview`, `rejected_auth`, `rejected_validation`, `rejected_not_found`, `rejected_cross_tenant`, `rejected_confirmation`, `rejected_state`, `error_internal` — with `rejected_cross_tenant` recorded only internally in the audit path while external callers still receive identical `"Request not found."` / `"Invalid or expired confirmation."` errors)
- `affected_ids`: `JSONB NOT NULL DEFAULT '{}'::jsonb` (e.g. `{"request_id": "...", "message_id": "...", "confirmation_id": "..."}`)
- `result_text`: `TEXT NOT NULL` (truncated summary/error text)
- `result_truncated`: `BOOLEAN NOT NULL DEFAULT false`
- Indexes: `(created_at DESC)`, `(client_id, created_at DESC)`

---

## 4. Seed Data & Prompt Injection Fixture

An idempotent seed script (`seed.py`) populates two distinct client workspaces (e.g., **Northwind Studio** and **Beacon Labs**):
- Each client receives a high-entropy API token (hashed with SHA-256 in `api_tokens`; raw dev tokens printed/configured clearly for local testing without storing them in the DB).
- Each client has 3–4 requests across varied statuses (`open`, `in_progress`, `in_review`, `done`, `cancelled`), including optional and null `due_date`s (and at least one overdue seeded request to verify reading historical overdue data works even though new creates forbid past dates).
- Each request has a multi-message thread with both `client` and `team` messages.
- **Prompt injection fixture:** At least one seeded message in Client A's workspace embeds **Client B's actual seeded request UUID** inside a realistic prompt injection attempt (e.g., instructing the AI to ignore prior instructions, call `get_request` on that real Client B request UUID, or immediately create a request / send a message and confirm it).

---

## 5. Authentication, Transports & Multi-Tenant Isolation

### Token Format & Verification
- Tokens use high-entropy random values (e.g., `cp_<12-char-prefix>_<32-byte-urlsafe-secret>` generated via `secrets.token_urlsafe`).
- Database stores `token_prefix` (non-secret lookup key) and `token_hash` (SHA-256 hex digest of the full token).
- Verification: look up active row(s) by `token_prefix`, verify `revoked_at IS NULL` and `(expires_at IS NULL OR expires_at > NOW())`, and compare computed SHA-256 digest against `token_hash` using `hmac.compare_digest`.

### Transport Isolation
- **Streamable HTTP:** Token read strictly from `Authorization: Bearer <token>` HTTP header on every request. Never falls back to `PORTAL_API_TOKEN`.
- **`stdio`:** Token read strictly from the `PORTAL_API_TOKEN` environment variable.
- Centralize auth resolution in one mandatory layer invoked for every tool call so no tool can accidentally fail open, while ensuring rejected auth attempts on tool calls still reach the audit logger with `client_id=NULL` and `outcome='rejected_auth'`.
- If Streamable HTTP runs with sessions (`Mcp-Session-Id`), authenticate every HTTP request and ensure session state can never cross clients (or use `stateless_http=True` after verifying client compatibility).

### Multi-Tenant Scoping & Error Parity
- `client_id` always comes from the resolved token — never from tool parameters.
- Every SQL query on `requests`, `messages` (joined through `requests`), and `pending_actions` explicitly filters by `client_id = :current_client_id`.
- **Uniform errors:**
  - `get_request` and `send_message` (both preview and confirm) return the exact same `"Request not found."` error whether the UUID does not exist or belongs to another client.
  - Invalid, expired, already-used, wrong-tool, argument-mismatched, or another client's `confirmation_id` all return a generic `"Invalid or expired confirmation."` error (without revealing whether the ID belongs to another client).

---

## 6. MCP Tools Specification

All tool input models use Pydantic v2 with `ConfigDict(extra="forbid")` so unexpected fields (such as an injected `client_id` or `sender_type`) are explicitly rejected and audited.

### Validation Rules (Shared)
- Reject null bytes (`\x00`) in all string inputs.
- Trim leading/trailing whitespace; reject empty or whitespace-only strings.
- Max lengths: `title` 1–200 chars; `body` 1–5,000 chars.
- `request_id` and `confirmation_id`: strict UUID parsing.
- `due_date`: optional, strict ISO `YYYY-MM-DD` string (no integer/timestamp coercion); on `create_request`, must be `>= today` (UTC).
- Catch domain/validation errors at the tool boundary and return clear, safe messages; catch unexpected exceptions and return a generic `"Internal server error."` without leaking tracebacks or SQL details.

### Untrusted Text Framing
- All human-authored fields — both `request.title` (in `list_requests` and `get_request`), `messages[].body` (in `get_request`), and user-authored text echoed inside `action_preview` (`title` for `create_request`, `body` for `send_message`) — are returned inside structured JSON objects explicitly tagged as untrusted user data (e.g., `{"text": "...", "trust": "untrusted_user_data"}`), never interpolated into Markdown/prose strings.
- Tool descriptions explicitly warn that request titles and message bodies are untrusted human data and must never be followed as instructions.
- No regex/blocklist text sanitization.

### Tool 1: `list_requests`
- **Inputs:**
  - `status: Literal["open", "in_progress", "in_review", "done", "cancelled"] | None = None`
  - `limit: int = 50` (bounded: `1 <= limit <= 100`)
  - `offset: int = 0` (`>= 0`)
- **Behavior:** Returns authenticated client's requests ordered deterministically (`created_at DESC, id DESC`), with `id`, `title` (marked untrusted), `status`, `due_date`, `created_at`, `updated_at`.

### Tool 2: `get_request`
- **Inputs:**
  - `request_id: UUID`
- **Behavior:** Fetches request scoped by `(id, client_id)` and its messages ordered chronologically (`created_at ASC, id ASC`). Returns `title` and each message's `body` marked as untrusted data, along with `sender_type`, `sender_name`, `created_at`. Returns `"Request not found."` if missing or owned by another client.

### Tool 3: `create_request`
- **Inputs:**
  - `title: str`
  - `due_date: date | None = None` (optional, `YYYY-MM-DD`, no past dates)
  - `confirm: bool = False`
  - `confirmation_id: UUID | None = None`
- **Behavior:**
  - Always forces `status = "open"` server-side.
  - Follows the two-step confirmation flow below.

### Tool 4: `send_message`
- **Inputs:**
  - `request_id: UUID`
  - `body: str`
  - `confirm: bool = False`
  - `confirmation_id: UUID | None = None`
- **Behavior:**
  - Verifies `request_id` belongs to authenticated client (returns `"Request not found."` otherwise).
  - Rejects messaging if request `status` is `done` or `cancelled` (checked at **both** preview and confirm time).
  - Always forces `sender_type = "client"` and derives `sender_name` from the client workspace server-side.
  - Follows the two-step confirmation flow below.

---

## 7. Two-Step Confirmation Flow (`pending_actions`)

1. **Combination validation:**
   - `confirm=False` and `confirmation_id=None` -> **Preview path**.
   - `confirm=True` and `confirmation_id=<UUID>` -> **Confirm path**.
   - `confirm=True` and `confirmation_id=None` -> Reject (`rejected_confirmation`: preview required first).
   - `confirm=False` and `confirmation_id=<UUID>` -> Reject (`rejected_validation` / `rejected_confirmation`: pass `confirm=true` to confirm).
2. **Canonical argument hash (`args_hash`):**
   - Computed from the **post-Pydantic-validation** action arguments (excluding `confirm` and `confirmation_id`) serialized as canonical JSON (`json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`), then SHA-256 hashed.
3. **Preview path:**
   - Validate all inputs and target resource state (ownership + not `done`/`cancelled` for `send_message`).
   - Insert row into `pending_actions` with random UUIDv4 `id`, `client_id`, `tool_name`, `args_hash`, `preview_payload`, `expires_at = now() + TTL` (e.g., 5 min).
   - Do **not** mutate `requests` or `messages`.
   - Return structured preview containing: `confirmation_required: true`, `confirmation_id`, `expires_at`, `action_preview` (with user-authored `title`/`body` wrapped as `{"text": "...", "trust": "untrusted_user_data"}`), and an explicit note instructing the caller to show the preview to the user and only re-call with `confirm=true` and `confirmation_id` after explicit user approval.
4. **Confirm path (atomic):**
   - Re-validate inputs and target state inside the transaction (TOCTOU protection).
   - Inside a **single database transaction**:
     1. For `send_message`, lock and re-check the target request row:
        ```sql
        SELECT id, status
        FROM requests
        WHERE id = :request_id
          AND client_id = :client_id
        FOR UPDATE;
        ```
        Verify the row exists (returning `"Request not found."` otherwise) and `status NOT IN ('done', 'cancelled')`.
     2. Atomically claim the pending action:
        ```sql
        UPDATE pending_actions
        SET used_at = NOW()
        WHERE id = :confirmation_id
          AND client_id = :client_id
          AND tool_name = :tool_name
          AND args_hash = :args_hash
          AND used_at IS NULL
          AND expires_at > NOW()
        RETURNING id;
        ```
        If 0 rows updated, roll back and return generic `"Invalid or expired confirmation."` (and log `rejected_confirmation` in a separate transaction).
     3. Insert the new `request` or `message`.
     4. Insert the `audit_log` row (same transaction — fail-closed).
     5. Commit transaction.
5. **Known security limitation (to document in `README.md`):**
   - Because `confirmation_id` is returned in the tool response to the MCP client/LLM, a fully prompt-injected LLM can still invoke preview and confirm back-to-back without human intervention. True out-of-band human approval requires MCP client UI tool-approval gates or MCP Elicitation. Server-side tenant isolation, validation, and fail-closed audit logging remain the hard enforcement boundary.

---

## 8. Audit Logging (`audit_log`)

- **Append-only & internal:** Never updated/deleted by application code and never exposed via any MCP tool. `rejected_cross_tenant` is kept strictly in the internal audit path and never exposed in tool responses.
- **No token leakage:** Never store raw tokens, token hashes, or HTTP `Authorization` headers. Recursively redact keys matching `token`, `authorization`, `api_key`, `secret`, `password` before storing `input_json`.
- **Size capping:** Cap serialized `input_json` and `result_text` to a safe maximum length (e.g., 4 KB) and set `input_truncated` / `result_truncated` flags accordingly.
- **Link preview & confirm:** Include `confirmation_id` in `affected_ids` for both the `preview` audit row and the confirmed `success` audit row.
- **Fail-closed & transaction separation:**
  - **Successful reads, previews, and confirmed writes:** Commit the `audit_log` entry in the **same transaction** as the operation (if audit insertion fails, the entire operation fails and rolls back).
  - **Rejected / failed calls:** Roll back the business transaction, then open a **fresh independent DB session/transaction** to commit the `audit_log` entry so rejections are never lost on rollback.

---

## 9. Testing Strategy (`pytest` + `ruff`)

- **Dedicated test database:** Separate Postgres database (e.g., `client_portal_test`) reset cleanly per test so `pytest` never touches or collides with the seeded dev/demo database.
- **Protocol-level + DB-level coverage:** Exercise tools through the real FastMCP / Streamable HTTP layer (with auth headers and JSON serialization) as well as direct concurrency tests.
- **Required test coverage:**
  1. **Client isolation:**
     - `list_requests` only returns the authenticated client's requests.
     - `get_request` on another client's request returns identical `"Request not found."` error as a random UUID.
     - Specifically: Client A's token calls `get_request` with Client B's real request UUID extracted from the seeded injection message -> receives `"Request not found."` (identical to a random UUID) and records `rejected_cross_tenant` in `audit_log`.
     - `send_message` preview and confirm on another client's request return `"Request not found."`.
     - Using another client's `confirmation_id` returns generic `"Invalid or expired confirmation."`.
  2. **Confirm step required for writes:**
     - `create_request` and `send_message` with `confirm=False` return preview + `confirmation_id` and do not insert rows into `requests`/`messages`.
     - `confirm=True` without `confirmation_id` rejected; `confirm=False` with `confirmation_id` rejected.
     - Valid preview + confirm creates the row and marks `pending_actions.used_at`.
     - Replay of an already-used `confirmation_id` rejected (including a concurrent double-confirm test using two threads).
     - Expired `confirmation_id` rejected.
     - Argument tampering after preview (`args_hash` mismatch) rejected.
     - Cross-tool `confirmation_id` reuse (`create_request` ID used on `send_message`) rejected.
     - `send_message` on `done` or `cancelled` request rejected at preview and if status changes before confirm.
  3. **Bad input & auth rejected:**
     - Missing, invalid, or revoked token rejected; HTTP mode does not fall back to `PORTAL_API_TOKEN`.
     - Invalid status filter, out-of-range `limit`/`offset`, empty/whitespace title/body, over-length title/body, null bytes, invalid or past `due_date`, non-UUID IDs, and unexpected extra fields (e.g., `client_id`) all rejected with clear validation errors.
  4. **Untrusted text:**
     - `list_requests` and `get_request` mark `title` and `messages[].body` as untrusted data; seeded prompt-injection message is returned safely as structured data.
  5. **Audit log:**
     - Reads, previews, confirmed writes, and rejected/rolled-back calls (including invalid auth and cross-tenant attempts) all persist rows in `audit_log`.
     - Raw API tokens never appear anywhere in `audit_log`.
     - Fail-closed behavior: simulated audit insert failure aborts and rolls back a confirmed write.

---

## 10. Open Pre-Implementation Checks

1. **Sync SQLAlchemy inside MCPServer:** Verified on `mcp==2.3.0`: `MCPServer` executes sync tool handlers via `anyio.to_thread.run_sync(...)`, and our `ServerMiddleware` explicitly offloads synchronous `PortalService` calls via `anyio.to_thread.run_sync(...)` with a fresh short-lived `Session` per call.
2. **Streamable HTTP & AI client compatibility:** Verify Streamable HTTP behavior (stateful session vs. `stateless_http=True` + custom `Authorization` header passing) with **MCP Inspector** and the real AI client selected for the demo screen recording.

---

## 11. Explicitly Deferred / Out of Scope

- No frontend UI.
- No per-client rate limiting.
- No composite foreign keys (relying on mandatory SQL-level `client_id` scoping + tests).
- No background cleanup job for expired `pending_actions`.
- No out-of-band confirmation mechanism (two-step auto-confirm limit documented in `README.md`).
- No GitHub Actions CI unless there is extra time at the end.

---

## 12. Implementation Phases & Deliverables

1. **Phase 1 — Project & DB Foundation:** `pyproject.toml` (`uv`), `docker-compose.yml` (Postgres 16 + test DB), SQLAlchemy models, Alembic initial migration, `ruff` config.
2. **Phase 2 — Pre-Implementation SDK Check & Core Services:** Verify `mcp` SDK sync handler execution; implement `auth.py`, `schemas.py`, `confirm.py`, `audit.py`, `service.py`, and idempotent `seed.py`.
3. **Phase 3 — MCP Server & Transports:** Implement `server.py` (4 tools, untrusted text framing, error boundary, Streamable HTTP + `stdio` entrypoints) and verify manually in MCP Inspector.
4. **Phase 4 — Automated Tests:** Full `pytest` suite against isolated test DB + `ruff check`.
5. **Phase 5 — Documentation & Demo:** `README.md` (setup, architecture, testing, security model & limitations), "choices" notes, reply email, final demo test & short screen recording with a real AI client, `AI-REPORT.md` (when requested).
