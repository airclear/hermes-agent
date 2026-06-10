# docs-af 架构决策索引

本文记录 `docs-af` 下集成方案相关的架构决策。这里不建立完整 ADR 目录结构，只维护轻量索引，方便后续实现和评审时找到决策背景、取舍和引用文档。

## ADR-001: API Server 日志链路使用 X-Request-Id 做请求级关联

状态：已采纳

日期：2026-06-10

引用文档：

- [Hermes API Server 日志 Trace ID 调研与实施方案](./hermes-api-server-log-trace-id-plan.md)

### 背景

Langfuse 可以追踪 LLM 调用，但 Hermes 从 API Server 入口到 agent loop、tool 执行和本地日志的链路缺少请求级 Trace ID。当前 Hermes 已支持 `X-Hermes-Session-Id`，日志也会带 Hermes session id，但该能力只能做会话级关联。

### 决策

请求级日志关联采用上游传入的 `X-Request-Id`。

Hermes API Server 后续实现时应读取该 header，并把它注入 Hermes 日志。`X-Hermes-Session-Id` 继续表示 Hermes 会话，不承担请求级 Trace ID 语义。

### 备选方案

仅使用 Hermes session id：

- 优点：无需上游改造，当前已经可用。
- 缺点：只能关联到会话级；多轮或并发请求无法精确定位单次调用。

使用 W3C `traceparent`：

- 优点：更贴近分布式 tracing 标准。
- 缺点：当前上游约定优先使用 `X-Request-Id`，第一阶段引入 `traceparent` 会扩大协作面。

接入 OpenTelemetry：

- 优点：能力完整，可以覆盖跨服务 span、采样和导出。
- 缺点：超出当前“先打通日志链路”的目标，实施成本更高。

### 后果

采用 `X-Request-Id` 后，上游可直接用自己的请求 Trace ID 检索 Hermes 日志。Hermes 日志仍保留 session id，便于从单次请求继续追到同一会话上下文。

该决策不阻止未来支持 `traceparent` 或 OpenTelemetry；它只是第一阶段日志链路打通的最小兼容方案。
