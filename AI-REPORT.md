# AI Collaboration Report — Client Portal MCP Trial Task

This report summarizes how the candidate worked with AI in this chat while building the Client Portal MCP server, based strictly on `AI-LOG.md` and the conversation record.

---

## 1. Understanding of the Project

The candidate showed a clear grasp of the problem requirements, multi-tenant boundaries, and security tradeoffs at the design level:

- **Initial design ownership:** They arrived with a concrete architecture (discussed previously with Claude; the candidate stated the decisions were theirs) covering the 4 tools, 6 PostgreSQL tables, server-derived `client_id` from hashed API tokens, two-step confirmation bound to client/tool/argument hash, untrusted text framing, and logging rejected calls without logging tokens.
- **Concrete security refinements:** After the critical review of their initial plan, the candidate made specific, targeted adjustments rather than accepting everything wholesale:
  - Requested embedding **Client B's actual seeded request UUID** inside Client A's prompt-injection message and adding an explicit test verifying Client A gets `"Request not found."`.
  - Extended untrusted-data framing to user-authored text echoed inside `action_preview` (not only read responses).
  - Specified re-checking the target request's status inside the confirm transaction using `SELECT ... FOR UPDATE`.
  - Decided to keep `rejected_cross_tenant` strictly inside the internal `audit_log` path while keeping external responses identical to `"Request not found."`.
  - Made deliberate scope tradeoffs: skipped rate limiting, composite foreign keys, a `pending_actions` cleanup job, and GitHub Actions CI, and chose to document the two-step LLM auto-confirm limit in `README.md` instead of building out-of-band confirmation.
- **Operational hygiene:** Before initializing git and pushing, they explicitly verified `.gitignore` rules for `.env`, `.venv`, and token files and asked to scan tracked files for strings starting with `"cp_"` so no real dev token would be committed.

**Where understanding was less visible in this chat:**
- Once `PLAN.md` was finalized, implementation phases 2–5 were triggered with brief commands (`"start phase 2"`, `"start phase 3"`, `"commit phase 3 and start phase 4"`, `"lets start with phase 5"`). The candidate did not ask code-level questions or comment on `mcp==2.3.0`-specific details (such as `FastMCP` being renamed to `MCPServer`, `ArgModelBase` defaulting to `extra="ignore"`, or the `PortalMCPServer.call_tool` override).
- At the end of Phase 2, the AI explicitly asked whether to stay on `mcp==2.3.0` `MCPServer` or pin `mcp<2`; the candidate proceeded directly to git setup and `"start phase 3"` without replying directly to that question.

---

## 2. How the Candidate Works

The candidate worked in a structured, plan-first, phased style with explicit review gates, combining detailed specification upfront with concise delegation during implementation:

- **Plan before code:** Requested a critical review first with explicit instructions not to write code or change their decisions, turned the agreed decisions into `PLAN.md`, applied 5 targeted tweaks, and then executed Phase 1 through Phase 5 sequentially with stops and separate local commits per phase.
- **Controlled git workflow:** Directed exact commit groupings, requested staged file lists before each commit, kept pushes manual (`"Don't push anything yet"`, `"I'll add the GitHub remote and push myself"`), and paused before Phase 5 (`"commit phase 4 and do not start phase 5 yet."`).

**Real quoted requests:**
1. *"Review this plan critically: weaknesses, security gaps, missing edge cases, anything that could break isolation or the confirm flow. List each point separately and say how serious you think it is. Ask me clarifying questions if something is unclear."* (Initial turn, before any code was written.)
2. *"Put Client B's real request ID in the seeded injection message, and add a test where Client A's token asks for that ID and gets 'not found'. Mark the user text inside action_preview as untrusted too. In the confirm path, re-check the request status inside the transaction (SELECT ... FOR UPDATE). Decide on rejected_cross_tenant: keep it, but only in the audit path."* (Pre-Phase 1 refinements.)
3. *"Search the tracked files for strings starting with 'cp_' and tell me if any real token would be committed."* (Pre-commit secret verification.)
4. *"start phase 2"* / *"start phase 3"* / *"commit phase 3 and start phase 4"* (Short execution triggers after the plan was settled.)

---

## 3. Debugging

There was **no user-led debugging visible in this chat**. Every build, lint, SDK, or test failure occurred during AI-run commands and was diagnosed and fixed by the AI within the same turn:

1. **Docker daemon not running (Phase 1):** AI ran `docker compose up -d --wait` and hit `dial unix /Users/harry/.docker/run/docker.sock: connect: no such file or directory`. AI verified Alembic SQL generation offline (`--sql`) and reported the blocker. The candidate started Docker Desktop outside the chat before Phase 2, after which live Postgres migrations and `alembic check` succeeded.
2. **`mcp==2.3.0` rename of `FastMCP` to `MCPServer` (Phase 2):** AI ran the pre-implementation SDK inspection, hit `ModuleNotFoundError: No module named 'mcp.server.fastmcp'`, inspected `mcp.server.mcpserver` and `FuncMetadata.call_fn`, and adjusted Phase 3 to `MCPServer`.
3. **3 `ruff` `E501` line-length violations (Phase 2):** Found and fixed by AI in `confirm.py`, `schemas.py`, and `service.py`.
4. **`streamable_http_client` unpack `ValueError` in scratch verification script (Phase 3):** In `mcp==2.3.0`, `streamable_http_client` yields a 2-tuple `(read_stream, write_stream)` instead of 3 values. Found and fixed by AI during verification.
5. **`pytest` collection `ModuleNotFoundError: No module named 'tests'` (Phase 4):** Found by AI when running `pytest` and fixed by AI adding `tests/__init__.py`.
6. **8 `ruff` issues in `tests/` (`SIM117` nested `with` blocks and `I001` import sorting, Phase 4):** Found and fixed by AI.
7. **Flaky `test_expired_confirmation_id_rejected` failure (Phase 4):** Failed once on the first full `pytest` run (`52 passed, 1 failed`), then passed alone and on re-run. AI diagnosed host `datetime.now(UTC) - 2m` vs. Docker Desktop Postgres `func.now()` clock skew and updated the test to backdate via SQL `func.now() - text("interval '2 minutes'")`, after which all 53 tests passed with 0 warnings.

Because all errors were resolved by the AI inline, this log cannot measure how the candidate independently diagnoses runtime or test bugs.

---

## 4. Checking

**What the candidate verified or questioned in this chat:**
- Reviewed the AI's 11 critical-review points and 6 clarifying questions, explicitly deciding what to accept, defer, or reject.
- Stated *"For the sync DB point, I'll check how my SDK version handles it before changing anything"* (in practice, the AI performed the `FuncMetadata.call_fn` check at the start of Phase 2).
- Verified `.gitignore` coverage (`git status`, `git check-ignore`) and checked tracked files for leaked `"cp_"` tokens before committing and pushing.
- Paused between every phase for review (editor metadata showed `PLAN.md` and `AI-LOG.md` open between turns).

**What was used as generated (no visible edits or follow-up questions in chat):**
- All generated application code (`src/client_portal_mcp/*.py`), Alembic setup and migration (`0001_initial_schema.py`), `docker-compose.yml`, all 5 test suites (`tests/test_*.py`), and `README.md` were accepted without requested code changes or technical questions in chat.

**What the AI got wrong or had to correct (and whether the candidate caught it):**
- **Initial `FastMCP` assumption:** Both the candidate's initial brief and the AI's Phase 1 `PLAN.md` assumed `FastMCP`; `uv sync` installed `mcp==2.3.0`, where `FastMCP` was renamed to `MCPServer`. Caught by the AI during the Phase 2 SDK check; not commented on by the candidate.
- **`streamable_http_client` 3-tuple assumption (Phase 3 scratch script):** Caught and fixed by the AI on execution.
- **Missing `tests/__init__.py` and clock-skew-sensitive expiry test (Phase 4):** Both caught and fixed by the AI while running `pytest`.
- **Leftover no-op import line in `server.py` (Phase 3):** Caught and removed by the AI immediately after writing the file.
- No AI factual mistake or code defect was caught or flagged by the candidate during this chat (the candidate's interventions were all at the plan, scope, and git-hygiene level).

---

## 5. AI vs Me (Code & Content Share)

| Area | Estimated Share (AI vs. Candidate) | Certainty | Notes |
| :--- | :--- | :--- | :--- |
| **MCP server and tools** (`server.py`, `pyproject.toml` entrypoint) | ~100% AI code / candidate-owned transport & tool decisions | High | Written entirely in this chat; no manual code commits in git history. |
| **Data and access rules** (`models.py`, `db.py`, `config.py`, `alembic/`, `auth.py`, `service.py`, `seed.py`) | ~100% AI code / candidate-owned schema, scoping, & seed rules | High | Candidate defined the 6 tables, statuses, UUIDs, hashed tokens, `client_id` scoping, and injection target design; AI wrote all SQLAlchemy/Alembic/Python code. |
| **Safety** (`schemas.py`, `confirm.py`, `audit.py`, `errors.py`) | ~100% AI code / joint design finalized by candidate | High | Core design came from candidate's initial plan + critical review + candidate's pre-Phase 1 tweaks (`SELECT ... FOR UPDATE`, untrusted `action_preview`, internal-only `rejected_cross_tenant`, fail-closed audit); AI wrote all implementation code. |
| **Tests** (`tests/conftest.py`, `tests/test_*.py`) | ~100% AI code / candidate-specified scenarios | High | All 53 tests written and executed by AI; candidate specified key scenarios including the seeded injection UUID isolation test. |
| **Docs** (`PLAN.md`, `README.md`, `AI-LOG.md`, `AI-REPORT.md`) | ~100% AI-drafted text from candidate's brief & decisions | High | Candidate wrote the initial architectural summary and tweaks; AI authored `PLAN.md`, `README.md`, `AI-LOG.md`, and this report. |

---

## 6. What the AI Couldn't See

To read this report fairly, note the following work happened outside this chat:
- **Prior design discussion with Claude:** Before opening this workspace chat, the candidate worked through the problem requirements and settled on the core tech stack, 6-table schema, token hashing, confirmation token model, and audit log direction.
- **Local environment & git operations:** Starting Docker Desktop between Phases 1 and 2, adding the GitHub remote, and pushing commits to `origin/main` (observed via `git status` after Phases 2 and 4).
- **Silent code review in the editor:** The candidate paused after every phase to review files locally; any reading or inspection done without posting follow-up comments is not visible in this chat.
- **Manual testing, AI client demo, screen recording, and email:** Any hands-on testing with MCP Inspector, connecting a real AI client to the server, recording the screen-recording demo, and reviewing/sending the final reply email occurred outside this chat (including the gap between Phase 5 completion and requesting `"final report"`).
