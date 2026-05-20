# Hermes Agent File and Artifact Behavior

This document describes the current Hermes Agent behavior around file writes,
tool results, and streaming events. It is a current-state reference, not a
proposal.

## Summary

Hermes Agent can create and modify files through tools, but it does not
currently expose a unified artifact model or emit an `artifact.created` SSE
event.

Today there are three separate layers:

1. Tool execution writes files or produces URLs.
2. Tool results are returned to the agent as tool-message content, usually JSON
   strings.
3. API streaming endpoints expose text and tool lifecycle events, but only some
   endpoints expose full tool outputs.

The practical consequence is that an external adapter cannot rely on a single
`artifact.created` event. It must either inspect tool calls and tool results, or
Hermes must add a dedicated artifact event layer.

## File-Creating Paths

Hermes can write files through multiple mechanisms:

- `write_file`: creates or overwrites one file.
- `patch`: modifies, creates, deletes, or moves files via patch operations.
- `terminal`: can create files indirectly by running shell commands.
- `browser_vision`: captures a screenshot and returns a local screenshot path.
- `tts`: generates an audio file and returns the local file path.
- `image_generate`: returns an image URL or provider-defined image result.
- Other plugin or MCP tools may also write files or return file-like outputs.

Hermes does not currently normalize all of these into a common artifact object.

## Tool Result Shape

Tool results are produced by tool handlers as strings. In most built-in tools the
string is JSON, but the agent loop treats it as opaque tool content after
execution. Some special cases can return multimodal content, but file-oriented
tools usually return JSON strings.

### `write_file`

`write_file` returns write metadata, but not the path. The path is only present
in the original tool call arguments.

Tool arguments:

```json
{
  "path": "out/report.md",
  "content": "# Report\n..."
}
```

Typical successful tool result:

```json
{
  "bytes_written": 1234,
  "dirs_created": true,
  "lint": {
    "ok": true
  }
}
```

Typical failed tool result:

```json
{
  "bytes_written": 0,
  "dirs_created": false,
  "error": "Write denied: '...' is a protected system/credential file."
}
```

For artifact extraction, consumers must combine:

- path: `tool_args.path`
- size-ish metadata: `tool_result.bytes_written`
- success/failure: absence or presence of `tool_result.error`

### `patch`

`patch` returns affected file lists and a diff.

Typical result:

```json
{
  "success": true,
  "diff": "--- a/file.py\n+++ b/file.py\n...",
  "files_modified": ["file.py"],
  "files_created": ["new_file.py"],
  "files_deleted": [],
  "lint": {
    "file.py": {
      "ok": true
    }
  }
}
```

For artifact extraction:

- Newly created files are in `files_created`.
- Modified files are in `files_modified`.
- Deleted files are in `files_deleted`.
- The result may contain partial state plus `error` if a multi-file patch fails
  during apply.

### `browser_vision`

`browser_vision` captures a screenshot and returns the screenshot path.

Typical result:

```json
{
  "success": true,
  "analysis": "The page shows ...",
  "screenshot_path": "/path/to/browser_screenshot_xxx.png",
  "annotations": []
}
```

For artifact extraction, use `screenshot_path`.

### `tts`

`tts` writes an audio file and returns a media tag.

Typical result:

```json
{
  "success": true,
  "file_path": "/path/to/tts_20260516.mp3",
  "media_tag": "MEDIA:/path/to/tts_20260516.mp3",
  "provider": "openai",
  "voice_compatible": false
}
```

For artifact extraction, use `file_path`.

### `image_generate`

`image_generate` usually returns an image URL or provider-defined image field.

Typical result:

```json
{
  "success": true,
  "image": "https://example.com/generated-image.png"
}
```

Depending on the image provider, `image` may be a remote URL or a local path.
Hermes does not currently guarantee a single storage model for generated images.

## Agent Loop Behavior

The core agent loop executes model-requested tool calls, records the tool result
as a tool message, and then sends that tool message back to the model on the
next iteration.

For each tool call, the agent has access to:

- `tool_call.id`
- tool name
- parsed tool arguments
- raw tool result
- duration
- error detection result

The tool message appended to the conversation has this shape:

```json
{
  "role": "tool",
  "name": "write_file",
  "content": "{\"bytes_written\":1234,\"dirs_created\":true}",
  "tool_call_id": "call_xxx"
}
```

Large tool results may be persisted to an internal file by
`maybe_persist_tool_result()`, and the model may receive a shortened reference
instead of the full result. This is a context-budget behavior, not an artifact
API.

## Plugin Hooks

The generic dispatcher calls plugin hooks around tool execution:

- `pre_tool_call`
- `post_tool_call`
- `transform_tool_result`

`post_tool_call` receives:

- `tool_name`
- `args`
- `result`
- `task_id`
- `session_id`
- `tool_call_id`
- `duration_ms`

This is one of the current places where an integration can observe full tool
arguments and full raw tool result together. It is a plugin hook, not an SSE
event.

## API Server Streaming Behavior

Hermes has multiple API streaming surfaces. They do not expose the same level of
tool detail.

### `/v1/runs/{run_id}/events`

The run-event endpoint streams structured Hermes lifecycle events as SSE:

```text
GET /v1/runs/{run_id}/events
```

Current event types include:

- `message.delta`
- `tool.started`
- `tool.completed`
- `reasoning.available`
- `approval.request`
- `run.completed`
- `run.failed`
- `run.cancelled`

`tool.started` currently includes tool name and preview:

```json
{
  "event": "tool.started",
  "run_id": "run_xxx",
  "timestamp": 1710000000.0,
  "tool": "write_file",
  "preview": "write_file out/report.md"
}
```

`tool.completed` currently includes lifecycle metadata only:

```json
{
  "event": "tool.completed",
  "run_id": "run_xxx",
  "timestamp": 1710000001.0,
  "tool": "write_file",
  "duration": 0.123,
  "error": false
}
```

Important limitation: `/v1/runs/{run_id}/events` does not currently include the
full tool arguments or full tool result in `tool.completed`. Therefore it cannot
directly produce reliable artifact metadata without additional code.

### `/v1/chat/completions` Streaming

The chat-completions streaming path is OpenAI-compatible for assistant text. It
also has a custom `event: hermes.tool.progress` path for tool progress events in
some flows.

This stream is mainly optimized for chat rendering. It is not a stable artifact
event stream and should not be treated as an artifact API.

### `/v1/responses` Streaming

The Responses API streaming path exposes more detailed function-call events.
When `stream: true`, it emits OpenAI-style events such as:

- `response.created`
- `response.output_text.delta`
- `response.output_item.added` with `item.type == "function_call"`
- `response.output_item.done` with `item.type == "function_call"`
- `response.output_item.added` with `item.type == "function_call_output"`
- `response.output_item.done` with `item.type == "function_call_output"`
- `response.completed`
- `response.failed`

The streaming implementation uses `tool_start_callback` and
`tool_complete_callback`, so it can correlate:

- real `tool_call_id`
- tool name
- arguments
- raw tool result

The function-call output item contains the raw tool result as text:

```json
{
  "type": "response.output_item.added",
  "item": {
    "type": "function_call_output",
    "call_id": "call_xxx",
    "output": [
      {
        "type": "input_text",
        "text": "{\"bytes_written\":1234,\"dirs_created\":true}"
      }
    ],
    "status": "completed"
  }
}
```

This endpoint is currently the best API stream for an external adapter that
needs to infer file artifacts from tool outputs, because it exposes both
function-call arguments and function-call outputs in the stream.

## What Hermes Does Not Do Today

Hermes does not currently:

- emit `artifact.created`
- assign stable artifact IDs such as `art_xxx`
- maintain a central artifact registry
- compute MIME type and file size for every file-producing tool
- distinguish user-facing artifacts from incidental internal files
- normalize local paths and remote URLs into a single schema
- guarantee that terminal-created files are detected
- expose full tool result in `/v1/runs/{run_id}/events`

Any diagram that shows:

```json
{
  "object": "artifact.created",
  "artifact": {
    "id": "art_xxx",
    "name": "a.pdf"
  }
}
```

describes a desired integration layer, not the current Hermes behavior.

## Current Integration Guidance

For an external adapter that needs artifact awareness today, use one of these
approaches.

### Option 1: Use `/v1/responses` Streaming

Use `POST /v1/responses` with `stream: true`, then watch function-call and
function-call-output events.

Artifact inference rules:

- `write_file`: path from function-call arguments, metadata from output JSON.
- `patch`: paths from `files_created` and `files_modified`.
- `tts`: path from output JSON `file_path`.
- `browser_vision`: path from output JSON `screenshot_path`.
- `image_generate`: URL or path from output JSON `image`.

This option does not require a Hermes code change, but artifact inference lives
in the adapter.

### Option 2: Implement a Hermes Plugin

Use the `post_tool_call` hook to observe `args` and `result` together. The plugin
can write its own artifact records or forward events to an external system.

This gives more direct access than `/v1/runs/{run_id}/events`, but it requires
installing and maintaining a Hermes plugin.

### Option 3: Add First-Class Artifact Events

Add an artifact layer inside Hermes that:

1. Observes tool completion with tool name, arguments, result, session, run, and
   tool call ID.
2. Extracts candidate artifacts from known tool result shapes.
3. Stats local files to fill `size`, `mime_type`, `name`, and `path`.
4. Preserves remote URLs as URL artifacts.
5. Emits a dedicated SSE event, for example:

```json
{
  "event": "artifact.created",
  "object": "artifact.created",
  "run_id": "run_xxx",
  "tool_call_id": "call_xxx",
  "artifact": {
    "id": "art_xxx",
    "name": "report.pdf",
    "path": "/abs/path/report.pdf",
    "mime_type": "application/pdf",
    "size": 12345,
    "source_tool": "write_file"
  }
}
```

This is the cleanest long-term API, but it is not implemented today.

## Recommended Artifact Extraction Matrix

| Tool | Current result field | Need args? | Notes |
| --- | --- | --- | --- |
| `write_file` | `bytes_written`, `error`, `lint` | Yes, `path` | Result does not contain path. |
| `patch` | `files_created`, `files_modified`, `files_deleted` | Usually no | Diff and lint may also be present. |
| `browser_vision` | `screenshot_path` | No | Local PNG screenshot. |
| `tts` | `file_path`, `media_tag` | No | Local audio file. |
| `image_generate` | `image` | No | May be URL or local path depending on provider. |
| `terminal` | tool-specific stdout/stderr | Yes, but insufficient | No reliable file detection without filesystem watching or command parsing. |
| MCP/plugin tools | provider-defined | Tool-specific | No global schema guarantee. |

## Caveats

Tool result JSON is not a formal artifact contract. It is stable enough for
internal tool behavior, but new tools and plugins can return different shapes.

`write_file` and `patch` are reliable for explicit agent file edits. `terminal`
is intentionally opaque: a shell command can create, modify, or delete arbitrary
files without Hermes knowing which outputs are user-facing artifacts.

Some files created by Hermes are internal state, caches, logs, screenshots, or
debug outputs. A first-class artifact layer should filter what is exposed to
users instead of treating every filesystem write as an artifact.
