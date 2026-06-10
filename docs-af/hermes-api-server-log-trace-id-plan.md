# Hermes API Server 日志 Trace ID 调研与实施方案

## 背景

Langfuse 可以覆盖 LLM 调用层面的 tracing，但它不覆盖 Hermes 从 API Server 入口进入后，在本地代码、agent loop、tool 执行和日志之间的链路。

这会带来一个排障缺口：上游系统或 APISIX 已经有自己的 Trace ID，但 Hermes 日志目前只能按 Hermes 自己的 session 维度检索，不能直接按上游一次请求的 Trace ID 检索。

## 当前能力

Hermes API Server 已支持上游传入 `X-Hermes-Session-Id`。当上游传入该 header 时，Hermes 会使用这个 session id 继续对应会话，并在响应头里返回 `X-Hermes-Session-Id`。

Hermes 日志也已经有 session tag 机制。agent turn 开始后，日志行会带上当前 Hermes session id，便于用 session id 过滤 `agent.log`、`errors.log` 和 `gateway.log`。

因此，如果上游不改造 Trace ID 透传，但它记录了自己的 `trace_id`、自己的 `session_id` 和 Hermes 返回或使用的 `hermes_session_id`，可以建立下面的弱关联：

```text
upstream_trace_id + upstream_session_id -> hermes_session_id
```

排障时再用 `hermes_session_id` 到 Hermes 日志里检索。

这个方式可以串起会话级日志，但不能精确到单次请求。

## 关键限制

仅依赖 Hermes session id 有几个边界：

- 同一个 Hermes session 下可能有多轮用户请求，日志会混在一起。
- 同一个 session 如果出现并发请求，单靠 session id 无法区分是哪一次上游调用。
- 请求如果在 Hermes 返回 `X-Hermes-Session-Id` 前失败，上游可能拿不到完整映射。
- Hermes 日志里没有上游 Trace ID，排查时不能直接 grep 上游 trace 值。

因此，session id 适合做会话级关联，不适合做请求级 tracing。

## 推荐方向

推荐把上游请求级 Trace ID 通过 `X-Request-Id` 传给 Hermes API Server，并让 Hermes 把该值写入所有相关日志。

目标日志形态：

```text
2026-06-10 12:00:00 INFO [api-xxxx] [trace=req-123] agent.conversation_loop: conversation turn ...
```

这里：

- `[api-xxxx]` 是 Hermes session id。
- `[trace=req-123]` 是上游传入的 `X-Request-Id`。

这样排障时可以直接用上游 Trace ID 检索 Hermes 日志，并进一步结合 Hermes session id 查看同一会话的上下文。

## 实施方案

### 1. API Server 入口读取 `X-Request-Id`

在 API Server 的 aiohttp middleware 中读取请求 header：

```text
X-Request-Id: req-123
```

处理规则：

- header 为空时不生成新的 Trace ID，避免制造和上游链路无关的伪 trace。
- header 包含换行、空字节等控制字符时拒绝或忽略，避免日志注入。
- 长度建议限制为 256 字符。
- 响应头回传同一个 `X-Request-Id`，方便调用方确认 Hermes 已接收该值。

### 2. 日志系统注入 trace tag

在 Hermes logging 模块中新增请求 Trace ID 上下文：

```text
set_trace_context(trace_id)
clear_trace_context()
get_trace_context()
```

Trace ID 应使用 `ContextVar` 保存，而不是继续扩展 thread-local。原因是 API Server 是 aiohttp 异步入口，并且会把 agent 执行丢到 executor 线程中，`ContextVar` 更适合表达请求级上下文。

LogRecordFactory 在创建每条日志时注入 `trace_tag` 字段。日志格式在现有 `session_tag` 后追加 `trace_tag`，当没有 Trace ID 时输出为空，保持现有日志可读性。

### 3. API Server executor 显式传播 context

API Server 的 agent 执行会进入 `run_in_executor`。仅在 aiohttp handler 中设置 Trace ID 不够，因为 executor 线程默认不会可靠继承当前请求上下文。

需要在提交 executor 前复制上下文：

```text
ctx = contextvars.copy_context()
await loop.run_in_executor(None, ctx.run, run_agent_turn)
```

`/v1/chat/completions`、`/v1/responses` 和 `/v1/runs` 等会触发 agent run 的路径都应遵循同一规则。

### 4. 保持现有 ID 语义不变

这次改造不替换现有 ID：

- `X-Hermes-Session-Id` 继续表示 Hermes 会话。
- agent 内部 `turn_id` 和 `api_request_id` 继续表示 Hermes 内部 turn / LLM API 调用。
- `X-Request-Id` 只表示上游请求级 Trace ID，用于日志关联。

## 验证方案

### 日志单测

需要覆盖：

- 未设置 Trace ID 时，日志不出现 trace tag。
- 设置 Trace ID 后，LogRecord 包含 `trace_tag`。
- 文件日志包含 `[trace=req-123]`。
- session tag 和 trace tag 可以同时出现。
- 并发请求的 Trace ID 不串线。

### API Server 测试

需要覆盖：

- 请求携带 `X-Request-Id` 时，响应头回传同一个值。
- handler 内日志带上 `trace=req-123`。
- executor 线程内 agent 日志仍带上同一个 Trace ID。
- header 缺失时不生成伪 Trace ID。
- 非法 header 不污染日志。

## 落地顺序

1. 在 logging 模块增加 Trace ID context 和 `trace_tag` 注入。
2. 在 API Server 增加 `X-Request-Id` middleware。
3. 修正 API Server agent executor 的 context 传播。
4. 增加 logging 和 API Server 测试。
5. 用真实请求验证 `X-Request-Id` 可以从上游日志串到 Hermes 日志。

## 结论

如果上游不改造，当前可以通过 `upstream_trace_id + upstream_session_id -> hermes_session_id` 做会话级弱关联。

如果要做到请求级精确关联，需要上游把 Trace ID 作为 `X-Request-Id` 传给 Hermes，并由 Hermes 把它注入日志。该方案改造小，和现有 session id 机制兼容，也不要求第一阶段引入 OpenTelemetry。
