# PRD: ACP External Session ID & User ID Passthrough to MCP

## Problem Statement

When Hermes is used as an ACP (Agent Client Protocol) backend behind an upstream orchestration system (e.g. a custom IDE plugin, a web dashboard, or a multi-tenant platform), there is no way to pass externally-generated identifiers — specifically a **session ID** and a **user ID** — through to the ACP session. This means:

1. The upstream system cannot correlate Hermes ACP sessions with its own session management (every ACP session gets a server-generated UUID).
2. When the Hermes agent calls MCP (Model Context Protocol) servers, those servers receive no information about which user is making the request — breaking multi-tenant authorization, audit logging, and user-scoped data access on the MCP server side.

The Gateway API Server already supports both `X-Hermes-Session-Id` and user identity propagation. The ACP adapter supports neither.

## Solution

Extend the ACP adapter to:

1. Accept an optional external **session ID** and **user ID** from the ACP client via the protocol's native `_meta` extensibility field on `session/new`.
2. Persist `user_id` to the SessionDB (which already has the column).
3. Propagate `user_id` through the existing `gateway.session_context` ContextVar infrastructure (which already has a `_SESSION_USER_ID` ContextVar and `set_session_vars(user_id=...)` — they just aren't wired through ACP).
4. Read `user_id` from the ContextVar in the MCP tool client and pass it as `_meta.user_id` on every `call_tool()` request to MCP servers.

The MCP SDK already supports `meta=` on `call_tool()` — Hermes simply doesn't use it today. The `gateway.session_context` module already has `_SESSION_USER_ID` and `set_session_vars(user_id=...)` — ACP just doesn't call it with `user_id`.

This is a ~30-line change across 3 files, with zero new infrastructure.

## User Stories

1. As an upstream orchestration platform, I want to pass my own session ID when creating an ACP session, so that I can correlate Hermes sessions with my own session management system without maintaining a separate mapping table.
2. As an upstream orchestration platform, I want to pass a user ID when creating an ACP session, so that downstream MCP servers can identify which user is making tool calls.
3. As an MCP server developer, I want to receive the user ID in the `_meta` field of `tools/call` requests, so that I can enforce per-user authorization on tool execution.
4. As an MCP server developer, I want to receive the user ID in `_meta`, so that I can scope data access to the requesting user (multi-tenant data isolation).
5. As an MCP server developer, I want to receive the user ID in `_meta`, so that I can write audit logs that attribute tool calls to specific users.
6. As a Hermes operator, I want ACP sessions to have `user_id` persisted in the SessionDB, so that I can query and filter sessions by user in the admin interface.
7. As a Hermes operator, I want ACP sessions to have `user_id` persisted, so that `session_search` results include user attribution.
8. As an ACP client (editor), I want the `_meta` mechanism to be protocol-compliant (using ACP's native `_meta` extensibility field), so that I don't need to implement any non-standard extensions.
9. As a developer, I want the `user_id` propagation to use the existing `ContextVar` infrastructure, so that concurrent ACP sessions don't clobber each other's user context (thread-safety).
10. As an ACP client, I want to still work correctly when I don't pass `_meta`, so that the change is fully backward-compatible.
11. As a Hermes user using a standard editor (Zed, VS Code) that doesn't send `_meta`, I want everything to work exactly as before — server-generated UUIDs, no user_id.
12. As an MCP server, I want to receive `user_id` as `_meta.user_id` only when one is available, so that I can gracefully handle the absent case (no regression for non-ACP paths).
13. As a developer integrating Hermes into a custom platform, I want the `_meta.hermes` namespace to be documented, so that I know the exact schema for passing session and user IDs.

## Implementation Decisions

### Module 1: ACP Session Manager (`acp_adapter/session.py`)

- Add `user_id: str = ""` field to the `SessionState` dataclass.
- `create_session()` gains two optional parameters: `session_id: str | None` and `user_id: str | None`. When `session_id` is provided, use it instead of generating `uuid4()`. When `user_id` is provided, store it on the state.
- `_persist()` passes `user_id=state.user_id or None` to `db.create_session()`. The SessionDB schema already has the `user_id TEXT` column and `create_session()` already accepts `user_id` as a kwarg — this is purely a wiring gap.
- `_restore()` reads `user_id` from the DB row and sets it on the restored `SessionState`.
- When `session_id` is provided externally and collides with an existing session, the existing `db.create_session()` uses `INSERT OR IGNORE`, so the collision is a no-op at the DB level. The in-memory `_sessions` dict will still use the external ID.

### Module 2: ACP Server (`acp_adapter/server.py`)

- `new_session()` extracts `_meta` from `**kwargs` (the ACP SDK passes `field_meta` as the Python attribute name for the JSON `_meta` field). The expected shape:

  ```json
  {
    "_meta": {
      "hermes": {
        "session_id": "optional-external-session-id",
        "user_id": "optional-user-id"
      }
    }
  }
  ```

  The `hermes` namespace avoids collisions with other ACP implementations that might use `_meta` for their own purposes. Both fields are optional — omitting either falls back to current behavior (UUID / NULL user_id).

- `_run_agent()` already calls `set_session_vars(session_key=session_id)`. Change to also pass `user_id=state.user_id`. The `_run_agent` function already runs inside a `contextvars.copy_context().run()` call, so the ContextVar write is isolated from other concurrent ACP sessions on the shared `ThreadPoolExecutor`.

### Module 3: MCP Tool Client (`tools/mcp_tool.py`)

- Before `server.session.call_tool(tool_name, arguments=args)`, read the user ID from the session context:

  ```python
  from gateway.session_context import get_session_env
  user_id = get_session_env("HERMES_SESSION_USER_ID")
  ```

- Build a `meta` dict when user_id is present:

  ```python
  mcp_meta = {"user_id": user_id} if user_id else None
  ```

- Pass to the MCP SDK:

  ```python
  result = await server.session.call_tool(tool_name, arguments=args, meta=mcp_meta)
  ```

- The `meta` parameter is already supported by the MCP SDK's `call_tool()` signature (`mcp/client/session.py:368`). It gets serialized as `_meta` in the JSON-RPC request. The MCP server receives it via `RequestParams.Meta` which has `extra="allow"`, so arbitrary fields like `user_id` pass through without server-side schema changes.

- When `user_id` is empty (non-ACP paths, ACP without `_meta`, CLI, gateway, etc.), `mcp_meta` is `None` and the `call_tool` call is identical to today — zero behavioral change for existing users.

### What Does NOT Change

- `gateway/session_context.py` — `_SESSION_USER_ID` ContextVar and `set_session_vars(user_id=...)` already exist. No new ContextVar or helper needed.
- `hermes_state.py` — The `sessions.user_id TEXT` column and `create_session(user_id=...)` parameter already exist.
- `mcp/client/session.py` — The `meta=` parameter on `call_tool()` already exists in the SDK.
- ACP protocol schema — `_meta` / `field_meta` is a standard ACP extensibility field present on all request types. No schema changes.

### Schema: `_meta` Contract

The `hermes` namespace within `_meta` is defined as:

```json
{
  "hermes": {
    "session_id": "string | null — external session ID (replaces server UUID)",
    "user_id": "string | null — user identity for MCP propagation and DB storage"
  }
}
```

Both fields are optional. Absent fields fall back to current behavior. Unknown fields within `hermes` are ignored (forward-compatible).

### MCP Server Reception

MCP servers receive the user ID at:

```json
{
  "method": "tools/call",
  "params": {
    "name": "some_tool",
    "arguments": { ... },
    "_meta": {
      "user_id": "user-abc-123"
    }
  }
}
```

The MCP SDK exposes this via the request's `_meta` field on `CallToolRequestParams`. Server implementations read it from the request params.

## Testing Decisions

### What Makes a Good Test

- Test the external behavior: given an ACP `session/new` with `_meta.hermes`, does the resulting session have the correct `session_id` and `user_id`? Does the MCP `call_tool` receive `_meta.user_id`?
- Do not test internal implementation details like ContextVar state or SessionManager dict internals.
- Use `_isolate_hermes_home` fixture (autouse in `tests/conftest.py`) to avoid touching `~/.hermes/`.
- Mock `Path.home()` and set `HERMES_HOME` env var for profile-safe tests (per the project's profile testing pattern).

### Modules to Test

1. **SessionManager** (`tests/acp/test_session_manager.py`):
   - `create_session()` with no args → UUID, empty user_id (backward compat)
   - `create_session(session_id="ext-123")` → uses external ID
   - `create_session(user_id="user-abc")` → persists to DB, restores correctly
   - `_persist()` writes `user_id` to SessionDB
   - `_restore()` reads `user_id` from DB

2. **ACP Server `_meta` parsing** (`tests/acp/test_server_meta.py`):
   - `session/new` with `_meta.hermes.session_id` → session uses that ID
   - `session/new` with `_meta.hermes.user_id` → session has user_id
   - `session/new` without `_meta` → unchanged behavior
   - `session/new` with `_meta` but no `hermes` key → ignored (no crash)
   - `session/new` with `_meta.hermes` but empty fields → unchanged behavior

3. **MCP meta injection** (`tests/tools/test_mcp_meta.py`):
   - `call_tool` with `HERMES_SESSION_USER_ID` set in ContextVar → MCP SDK receives `meta={"user_id": "..."}` 
   - `call_tool` without user_id ContextVar → MCP SDK receives `meta=None` (no change from current behavior)
   - `call_tool` with empty string user_id → treated as absent

### Prior Art

- `tests/acp/test_session_manager.py` — existing test patterns for SessionManager (if present; check for `tests/acp/` directory)
- `tests/acp/test_server.py` — existing ACP server tests
- `tests/tools/test_mcp_tool.py` — existing MCP tool tests
- `tests/hermes_cli/test_profiles.py` — profile-aware testing patterns with `monkeypatch.setattr(Path, "home", ...)`

## Out of Scope

- **Gateway API Server changes** — already supports `X-Hermes-Session-Id` and user identity. No modifications needed.
- **ACP `session/load` / `session/resume`** — these already accept client-supplied `session_id` for reconnection. The external session_id from `session/new` is the new capability.
- **ACP `session/fork`** — forked sessions always get a new server-generated UUID. External ID on fork is not in scope.
- **Plugin system for user_id injection** — a plugin hook to inject user_id was considered and rejected. The `_meta` approach is simpler, protocol-compliant, and doesn't require plugin discovery ordering guarantees.
- **Long-term memory scope key (`X-Hermes-Session-Key`)** — the ACP adapter currently uses the ACP session UUID as the `gateway_session_key`. Mapping an external session key for Honcho/etc. is a separate concern.
- **ACP Proxy / Monkey-Patch approaches** — evaluated and rejected in favor of a small, targeted source change. These approaches had higher maintenance cost and version-fragility risk.
- **MCP server-side implementation** — this PRD covers the Hermes client side only. MCP servers are responsible for reading `_meta.user_id` and acting on it.

## Further Notes

- **Total estimated change**: ~30 lines across 3 files (`acp_adapter/session.py`, `acp_adapter/server.py`, `tools/mcp_tool.py`). No new files, no new dependencies.
- **Thread safety**: The `user_id` propagation uses `ContextVar` via the existing `set_session_vars()` / `get_session_env()` infrastructure. ACP's `_run_agent()` already runs inside `contextvars.copy_context().run()`, so concurrent sessions on the shared `ThreadPoolExecutor(max_workers=4)` are fully isolated.
- **Backward compatibility**: Every change is additive. When no `_meta` is sent (standard editors like Zed/VS Code), behavior is identical to today. When `user_id` is absent, MCP `call_tool` is called with `meta=None` — identical to today.
- **Security**: `user_id` from `_meta` is untrusted input from the ACP client. MCP servers must not trust it for authorization without additional verification (e.g., the ACP client is the editor process running locally under the user's OS account, so the trust boundary is the local machine). For remote/multi-tenant deployments, the MCP server should validate user_id against its own auth system.
- **The `_meta` field naming**: ACP uses `field_meta` as the Python attribute name (Pydantic alias for JSON `_meta`). The ACP SDK's schema already defines `field_meta` on all request types. Hermes should read from both `kwargs.get("_meta")` and `kwargs.get("field_meta")` for robustness.
