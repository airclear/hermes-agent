# Hermes Agent API COT and Reasoning Event Behavior

This document describes the current Hermes Agent API server behavior around
reasoning, COT-like progress, and streaming events.

It uses "COT" only as an integration shorthand. Hermes does not currently expose
a stable raw chain-of-thought API. The only public API event that resembles
reasoning progress is a bounded `reasoning.available` event on the run-events
endpoint.

## Summary

Hermes API server exposes three main agent-facing API surfaces:

- `/v1/runs`
- `/v1/chat/completions`
- `/v1/responses`

Only `/v1/runs/{run_id}/events` currently emits a reasoning-like event:

```json
{
  "event": "reasoning.available",
  "run_id": "run_xxx",
  "timestamp": 1710000000.0,
  "text": "..."
}
```

`/v1/chat/completions` streaming and `/v1/responses` streaming do not currently
emit public reasoning/COT events.

Hermes also has an ACP adapter. ACP is not one of the HTTP API server endpoints,
but it does expose model/provider reasoning deltas through ACP thought updates.
That means the internal reasoning plumbing exists; it is just not mapped into
every HTTP endpoint.

## Current Endpoint Matrix

| Endpoint | Streaming style | Tool events | Reasoning/COT event |
| --- | --- | --- | --- |
| `/v1/runs` + `/v1/runs/{run_id}/events` | Hermes run lifecycle SSE | Yes: `tool.started`, `tool.completed` | Yes: `reasoning.available` |
| `/v1/chat/completions` with `stream: true` | OpenAI chat-completions SSE | Some custom `hermes.tool.progress` events | No |
| `/v1/responses` with `stream: true` | OpenAI Responses-style SSE | Yes: function call and function call output items | No |
| ACP adapter | ACP session updates | Yes: ACP tool-call updates | Yes: ACP thought text updates |

## Current Call Path

The important distinction is that Hermes has internal reasoning callbacks, but
each public surface chooses which callbacks to wire and which events to forward.

```mermaid
flowchart TD
    Provider["Model/provider response<br/>reasoning / reasoning_content / thinking blocks"]
    Agent["AIAgent<br/>normalizes text, tool calls, reasoning"]

    Provider --> Agent

    Agent --> StreamDelta["stream_delta_callback<br/>assistant visible text"]
    Agent --> ToolProgress["tool_progress_callback<br/>tool lifecycle + selected progress"]
    Agent --> ToolStartComplete["tool_start_callback / tool_complete_callback<br/>exact tool call/result correlation"]
    Agent --> ReasoningCb["reasoning_callback<br/>provider/model reasoning deltas"]

    StreamDelta --> ChatCompletions["/v1/chat/completions stream<br/>chat.completion.chunk delta.content"]
    ToolStartComplete --> ChatCompletionsTool["/v1/chat/completions stream<br/>custom hermes.tool.progress for tools"]

    StreamDelta --> Responses["/v1/responses stream<br/>response.output_text.delta"]
    ToolStartComplete --> ResponsesTools["/v1/responses stream<br/>function_call + function_call_output"]

    StreamDelta --> RunsText["/v1/runs/{run_id}/events<br/>message.delta"]
    ToolProgress --> RunsTools["/v1/runs/{run_id}/events<br/>tool.started / tool.completed"]
    ToolProgress --> RunsReasoning["/v1/runs/{run_id}/events<br/>reasoning.available"]

    ReasoningCb --> ACP["ACP adapter<br/>acp.update_agent_thought_text(text)"]

    ReasoningCb -. not currently mapped .-> ChatNoReasoning["/v1/chat/completions<br/>no public reasoning event"]
    ReasoningCb -. not currently mapped .-> ResponsesNoReasoning["/v1/responses<br/>no public reasoning event"]
```

Read this diagram as current behavior:

- The internal `reasoning_callback` path exists.
- ACP maps `reasoning_callback` to ACP thought text updates.
- `/v1/runs/{run_id}/events` exposes a separate bounded
  `reasoning.available` event through `tool_progress_callback`.
- `/v1/chat/completions` and `/v1/responses` do not currently map
  `reasoning_callback` into public stream events.

## `/v1/runs`

The `/v1/runs` API starts an asynchronous Hermes run:

```http
POST /v1/runs
```

It returns a `run_id`:

```json
{
  "run_id": "run_xxx",
  "status": "started"
}
```

The client then subscribes to:

```http
GET /v1/runs/{run_id}/events
```

This endpoint streams newline-delimited SSE messages whose JSON payloads contain
Hermes lifecycle events.

### Run Event Types

Current run event types include:

- `message.delta`
- `tool.started`
- `tool.completed`
- `reasoning.available`
- `approval.request`
- `run.completed`
- `run.failed`
- `run.cancelled`

### Reasoning Event

`/v1/runs/{run_id}/events` is the only current API server stream that exposes a
reasoning-like event.

Example:

```text
data: {"event":"reasoning.available","run_id":"run_xxx","timestamp":1710000000.0,"text":"I need to inspect the config path first..."}
```

Pretty-printed:

```json
{
  "event": "reasoning.available",
  "run_id": "run_xxx",
  "timestamp": 1710000000.0,
  "text": "I need to inspect the config path first..."
}
```

Important limitations:

- This is not a formal raw COT contract.
- The text is bounded; current agent code sends only a short reasoning/progress
  excerpt, approximately the first 500 characters.
- It is intended for progress display, not durable reasoning replay.
- It may be absent for many runs, depending on model behavior and how the agent
  turn is structured.
- It does not include token-level reasoning deltas.

### Tool Events

`tool.started` includes tool name and preview:

```json
{
  "event": "tool.started",
  "run_id": "run_xxx",
  "timestamp": 1710000000.0,
  "tool": "write_file",
  "preview": "write_file out/report.md"
}
```

`tool.completed` includes lifecycle metadata only:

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

The run-events stream does not currently include full tool arguments or full
tool results.

## `/v1/chat/completions`

The `/v1/chat/completions` endpoint follows the OpenAI chat-completions shape:

```http
POST /v1/chat/completions
```

With `stream: true`, it emits OpenAI-style chat completion chunks:

```text
data: {"id":"chatcmpl_xxx","object":"chat.completion.chunk","choices":[{"delta":{"content":"..."}}]}
```

It may also emit custom Hermes tool-progress SSE events in some flows:

```text
event: hermes.tool.progress
data: {"toolCallId":"call_xxx","status":"running","tool":"read_file",...}
```

### COT Behavior

`/v1/chat/completions` does not expose public COT/reasoning events.

The implementation intentionally keeps internal `_thinking` style events off
the wire. Assistant text deltas are streamed as normal `delta.content`; internal
reasoning progress is not exposed as a separate public event.

## `/v1/responses`

The `/v1/responses` endpoint follows an OpenAI Responses-style shape:

```http
POST /v1/responses
```

With `stream: true`, it emits events such as:

- `response.created`
- `response.output_text.delta`
- `response.output_text.done`
- `response.output_item.added`
- `response.output_item.done`
- `response.completed`
- `response.failed`

Tool calls are represented as response output items:

```json
{
  "type": "response.output_item.added",
  "output_index": 1,
  "item": {
    "type": "function_call",
    "status": "in_progress",
    "name": "read_file",
    "call_id": "call_xxx",
    "arguments": "{\"path\":\"README.md\"}"
  }
}
```

Tool results are represented as `function_call_output` items:

```json
{
  "type": "response.output_item.added",
  "output_index": 2,
  "item": {
    "type": "function_call_output",
    "call_id": "call_xxx",
    "output": [
      {
        "type": "input_text",
        "text": "{\"content\":\"...\"}"
      }
    ],
    "status": "completed"
  }
}
```

### COT Behavior

`/v1/responses` streaming does not currently emit reasoning/COT events.

There is no current equivalent of:

```text
event: response.reasoning.delta
event: reasoning.available
```

on this endpoint.

The Responses stream is currently better than `/v1/runs` for tool-call
correlation because it includes function-call arguments and function-call
outputs. It is not currently better for reasoning visibility, because reasoning
events are not mapped into this stream.

## Internal Reasoning Handling

Hermes has internal support for reasoning/thinking data from multiple providers.
Examples include:

- structured `reasoning`
- `reasoning_content`
- provider-specific `thinking` blocks
- Bedrock reasoning deltas
- Gemini thought parts
- Anthropic thinking blocks

These internal fields may be used by the agent loop, provider adapters, logging,
or display callbacks. They are not all exposed through API server SSE.

The API server currently wires public streams as follows:

- `/v1/runs/{run_id}/events` wires `tool_progress_callback` and forwards
  `reasoning.available`.
- `/v1/chat/completions` streams assistant text and selected tool progress, but
  keeps internal `_thinking` events off the wire.
- `/v1/responses` streams assistant text plus tool calls/results using
  `tool_start_callback` and `tool_complete_callback`; it does not map reasoning
  callbacks into Responses SSE events.

## ACP Adapter Behavior

ACP is different from the HTTP API server endpoints above. The ACP adapter does
wire Hermes' lower-level reasoning callback into the client session.

Current ACP wiring:

```python
agent.tool_progress_callback = tool_progress_cb
agent.thinking_callback = None
agent.reasoning_callback = reasoning_cb
agent.stream_delta_callback = stream_delta_cb
```

The `reasoning_cb` is built by `make_thinking_cb(...)`. When it receives text, it
sends an ACP session update:

```python
acp.update_agent_thought_text(text)
```

In practice, this means ACP clients can receive AgentThought-style updates for
provider/model reasoning deltas.

Important differences from `/v1/runs/{run_id}/events`:

- ACP does not use the run-events `reasoning.available` mapping.
- ACP's tool-progress callback intentionally ignores `reasoning.available`.
- ACP receives reasoning through `AIAgent.reasoning_callback`, which is closer to
  the provider/model reasoning delta path.
- ACP thought updates depend on the provider/model actually producing reasoning
  deltas.
- This is still not a stable raw COT export contract; it is a thought/progress
  UI channel.

So the current state is:

- Internal reasoning plumbing exists.
- ACP maps that plumbing to thought updates.
- `/v1/runs/{run_id}/events` exposes a bounded `reasoning.available` progress
  event.
- `/v1/chat/completions` and `/v1/responses` do not expose reasoning events.

## Integration Guidance

If an external adapter needs "thinking/progress" today, use:

```http
GET /v1/runs/{run_id}/events
```

and listen for:

```json
{
  "event": "reasoning.available"
}
```

Treat this as a progress hint, not a complete chain of thought.

If the adapter needs tool arguments and tool outputs, use:

```http
POST /v1/responses
```

with:

```json
{
  "stream": true
}
```

and listen for `function_call` and `function_call_output` items.

There is currently no single endpoint that provides both:

- complete tool-call argument/result correlation, and
- public reasoning/COT events.

If the integration can use ACP instead of HTTP API server endpoints, ACP is the
current path that exposes provider/model reasoning deltas as thought updates.
If the integration must use HTTP, `/v1/runs/{run_id}/events` is the only current
HTTP stream with a reasoning-like event.

## Recommended Future Event Shape

If Hermes adds first-class reasoning events to `/v1/responses`, the safest shape
would be a bounded reasoning summary/progress event rather than raw hidden COT.

Example:

```text
event: response.reasoning.summary.delta
data: {
  "type": "response.reasoning.summary.delta",
  "response_id": "resp_xxx",
  "delta": "Checking the config path before editing...",
  "sequence_number": 3
}
```

For `/v1/runs`, the existing shape could be kept:

```json
{
  "event": "reasoning.available",
  "run_id": "run_xxx",
  "timestamp": 1710000000.0,
  "text": "Checking the config path before editing..."
}
```

The important design constraint is that this should remain a progress summary
or model-provided reasoning summary, not an unrestricted raw chain-of-thought
dump.

## Current Bottom Line

For COT/reasoning-like events today:

- Use `/v1/runs/{run_id}/events`.
- Listen for `reasoning.available`.
- Do not expect this event from `/v1/chat/completions`.
- Do not expect this event from `/v1/responses`.
- ACP supports thought updates through `AIAgent.reasoning_callback`.
- Do not treat the event as complete raw COT.
