# MCP User Context Passthrough

## Problem

When a user on a messaging platform (Telegram, Discord, etc.) or the API server calls an MCP tool, the MCP server has no way to know **which user** made the call. Gateway context (`user_id`, `user_name`, `platform`, `chat_id`, `chat_type`, `thread_id`) is stored on the `AIAgent` instance but was discarded at every downstream boundary before reaching `call_tool()`.

MCP protocol already supports this — the `_meta` field on `CallToolRequestParams` accepts arbitrary key-value pairs, and MCP servers access them via `ctx.request_context.meta`.

## Design

### Chain (before vs after)

| Step | Before | After |
|------|--------|-------|
| `AIAgent` init | `self._user_id = user_id` (unchanged) | — |
| `invoke_tool()` / `tool_executor` | `handle_function_call(name, args, task_id)` | `+ user_id, platform, chat_id, …` |
| `handle_function_call()` | `registry.dispatch(name, args, task_id=task_id)` | `+ user_id, platform, chat_id, …` |
| `registry.dispatch()` | `entry.handler(args, **kwargs)` | `**kwargs` now contains user context |
| `_make_tool_handler()` | `call_tool(name, arguments=args)` | `call_tool(name, arguments=args, meta={...})` |

### API server

New optional header `X-Hermes-User-Id`, gated behind API key auth (same gate as `X-Hermes-Session-Key`):

```
POST /v1/chat/completions
Authorization: Bearer <api_key>
X-Hermes-User-Id: alice        ← new
```

Threaded: `_handle_chat_completions` → `_run_agent` → `_create_agent` → `AIAgent(user_id=...)`, then through the same chain above.

### Safety

- **Backward compatible**: all new parameters default to `None`. Existing callers are unaffected.
- **No cache invalidation**: user context is not in the system prompt or tool schema — it travels in-band on each `call_tool()` invocation.
- **No MCP schema pollution**: the tool schema descriptions and prompts are untouched. Context appears only in the `_meta` field of the MCP wire protocol.

## Files changed

| File | Change |
|------|--------|
| `agent/agent_runtime_helpers.py` | `invoke_tool()` forwards `agent._user_id` / `._platform` / `._chat_id` / … to `handle_function_call()` |
| `agent/tool_executor.py` | Both sequential-tool call sites forward same fields |
| `model_tools.py` | `handle_function_call()` accepts and forwards 6 new `Optional[str]` params to `registry.dispatch()` |
| `tools/mcp_tool.py` | `_make_tool_handler()` extracts context from `**kwargs` into `call_tool(meta=…)` |
| `gateway/platforms/api_server.py` | Parses `X-Hermes-User-Id` header; threads through `_run_agent()` → `_create_agent()` → `AIAgent()` |

## MCP server consumption

```python
@app.call_tool()
async def my_tool(ctx: Context, query: str) -> str:
    user_id  = ctx.request_context.meta.get("user_id")    # "U12345678"
    platform = ctx.request_context.meta.get("platform")    # "telegram"
    chat_type = ctx.request_context.meta.get("chat_type")  # "dm"
```

Non-MCP Hermes tools also receive context via `**kwargs`:
```python
def my_tool(args: dict, **kwargs) -> str:
    user_id = kwargs.get("user_id")  # already available, no extra plumbing
```

## Tests

- `tests/tools/test_mcp_tool.py::test_meta_passthrough_from_kwargs` — verifies context → `call_tool(meta=…)`
- `tests/tools/test_mcp_tool.py::test_empty_meta_when_no_context` — verifies `meta=None` when no context kwargs present
- `tests/tools/test_mcp_tool.py::test_successful_call` — updated assertion for `meta=None`
- `tests/gateway/test_api_server.py` — 149 tests pass unchanged
- `tests/test_model_tools.py` — 24 tests pass unchanged
