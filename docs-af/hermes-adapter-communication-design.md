# Hermes Go Adapter 与 Java Center 通讯设计补充

## 背景

Hermes 集成方案中已经确定：

```text
Java Center
  -> Go Hermes Adapter
    -> Hermes CLI / Hermes API Server
```

这里需要补充一个关键设计问题：Java Center 和 Go Adapter 之间到底如何通讯，以及文档中提到的“配对”过程承担什么职责。

结论先行：

- MVP 推荐使用 `HTTP/JSON + SSE`。
- 如果 Java Center 无法直接访问 Adapter，例如 Adapter 部署在用户本机、客户内网或 NAT 后面，则使用 Adapter 主动发起的反向长连接。
- 配对不是运行时消息机制，而是建立信任、注册实例、下发凭证和绑定路由关系的过程。

## 通讯通道拆分

Java Center 和 Go Adapter 的通讯应拆成两类。

### 1. 控制通道

推荐协议：HTTP/JSON。

用途：

- Adapter 绑定
- 心跳
- 健康检查
- profile 列表、创建、删除
- gateway 启动、停止、重启
- AgentSpec plan / apply / rollback
- run 创建
- run stop
- approval 响应

HTTP 的优点：

- Java 服务端接入简单。
- Go Adapter 实现简单。
- 易于调试，可以直接 curl。
- 易接入鉴权、审计、限流和网关。
- 和 Hermes API Server 的 HTTP 模型一致。

### 2. 事件通道

推荐协议：SSE，后续可扩展 WebSocket 或 gRPC streaming。

用途：

- `message.delta`
- `tool.started`
- `tool.completed`
- `reasoning.available`
- `approval.request`
- `approval.responded`
- `run.completed`
- `run.failed`
- `run.cancelled`

MVP 推荐 Java 到 Adapter 使用 SSE：

```text
Java Center
  --GET /runs/{id}/events-->
Go Adapter
  --GET /v1/runs/{hermesRunId}/events-->
Hermes API Server
```

前端是否使用 WebSocket 是 Java Center 自己的产品层选择：

```text
Browser
  <-> Java Center WebSocket
Java Center
  <-> Go Adapter HTTP/SSE
Go Adapter
  <-> Hermes API Server HTTP/SSE
```

Java Center 应把 Hermes SSE 事件转换成自己的业务事件后再推给前端，不应把 Hermes 原始事件直接作为业务事实源。

## 两种部署通讯模型

### 模型 A：Java 主动访问 Adapter

适用场景：

- Java Center 和 Adapter 在同一内网。
- Adapter 有稳定可访问地址。
- 企业内部部署。
- Kubernetes / VM / 私有云环境。

链路：

```text
Java Center
  -> Go Adapter HTTP API
    -> Hermes CLI
    -> Hermes API Server
```

运行时：

```text
Java Center POST /agents/{agentId}/runs
Go Adapter POST /v1/runs
Go Adapter 返回 adapterRunId / hermesRunId
Java Center GET /agents/{agentId}/runs/{adapterRunId}/events
Go Adapter 转发 Hermes SSE
```

优点：

- 架构简单。
- 故障定位直接。
- Java 保持强控制权。
- 不需要维护长连接状态。

缺点：

- Java 必须能访问 Adapter。
- Adapter 地址、端口、防火墙、证书和内网路由需要被治理。

MVP 如果是在企业内网，优先采用该模型。

### 模型 B：Adapter 主动连接 Java

适用场景：

- Adapter 安装在用户本机。
- Adapter 在客户内网或 NAT 后面。
- Java Center 是云端服务，无法主动访问 Adapter。
- 不希望暴露 Adapter 监听端口。

链路：

```text
Go Adapter
  -> Java Center WebSocket / gRPC stream
Java Center
  -> 通过已建立的反向连接下发 command
Go Adapter
  -> 通过同一连接回传 result / events
```

运行时：

```text
Adapter 建立 control stream
Java Center 在 stream 上发送 command: start_run
Adapter 调 Hermes API Server
Adapter 将 run events 回传到 stream
Java Center 持久化并推给前端
```

优点：

- 穿透 NAT 和防火墙更容易。
- Adapter 不需要暴露公网端口。
- 更适合 SaaS 控制台管理用户本机 Agent。

缺点：

- 协议复杂度更高。
- Java 需要维护在线连接、重连、command correlation、ack、超时。
- Adapter 离线时 Java 只能排队或失败。
- 事件背压和断线恢复要设计清楚。

如果未来要支持“用户本机安装 Adapter，云端 Java 控制台统一管理”，应该采用该模型。

## 推荐阶段策略

### MVP

采用模型 A：

```text
HTTP/JSON 控制
SSE 事件流
Java 主动访问 Adapter
```

MVP 需要解决的问题：

- Adapter 注册和鉴权。
- profile / gateway 状态管理。
- run 创建、事件消费、停止、审批。
- Java 侧事件持久化。

不要在第一版引入复杂反向长连接，除非部署环境明确要求 Java 无法访问 Adapter。

### 第二阶段

增加模型 B：

```text
Adapter -> Java Center 反向 WebSocket
Java 通过连接下发 command
Adapter 回传 result / events
```

该阶段需要补充：

- command id
- ack
- retry
- timeout
- adapter offline 状态
- queued command 策略
- event resume cursor
- connection drain

## 配对绑定流程

配对流程的目标不是传消息，而是建立以下关系：

```text
Java tenant / user / workspace
  -> Hermes instance_id
    -> Adapter identity
      -> profile / gateway / API Server runtime
```

### 推荐流程

1. Java Center 生成短期 pairing code。
2. 用户在 Hermes 宿主机执行安装命令。
3. Go Adapter 启动后携带 pairing code 请求 Java Center。
4. Java Center 校验 pairing code。
5. Java Center 生成 `instance_id` 和 `adapter_token`。
6. Adapter 将 `instance_id` 和 `adapter_token` 保存到本机安全存储。
7. Adapter 开始心跳上报。
8. Java Center 记录 Adapter 地址、版本、profile 状态、last_seen_at。

示例：

```text
Java Center:
  POST /api/hermes/pairing-codes
  -> pairing_code = "8F3K-29QX"

用户宿主机:
  curl -fsSL https://example.com/install-adapter.sh | sh -s -- --pairing-code 8F3K-29QX

Adapter:
  POST /api/hermes/adapters/bind
```

### Bind 请求

```http
POST /api/hermes/adapters/bind
Content-Type: application/json
```

```json
{
  "pairingCode": "8F3K-29QX",
  "adapterVersion": "0.1.0",
  "hostname": "devbox-01",
  "os": "darwin",
  "arch": "arm64",
  "hermes": {
    "version": "x.y.z",
    "home": "/Users/alice/.hermes"
  },
  "network": {
    "mode": "direct",
    "adapterUrl": "http://10.0.1.25:18700"
  }
}
```

### Bind 响应

```json
{
  "instanceId": "inst_01HX...",
  "adapterToken": "hat_...",
  "centerBaseUrl": "https://center.example.com",
  "heartbeatIntervalSeconds": 15,
  "mode": "direct"
}
```

### 本机保存内容

Adapter 本机只保存运行所需凭证：

```json
{
  "instanceId": "inst_01HX...",
  "adapterToken": "hat_...",
  "centerBaseUrl": "https://center.example.com",
  "mode": "direct"
}
```

不要把 Java 用户密码、业务 token、知识库凭证写入 Adapter 配置。业务凭证应通过 secret reference 下发，由 Adapter 在本机 secret store 或 profile `.env` 中按需渲染。

## 心跳与状态上报

Adapter 应定期向 Java Center 上报状态。

```http
POST /api/hermes/adapters/{instanceId}/heartbeat
Authorization: Bearer <adapterToken>
```

```json
{
  "status": "online",
  "adapterVersion": "0.1.0",
  "hermesVersion": "x.y.z",
  "profiles": [
    {
      "name": "agent-10001",
      "managed": true,
      "gatewayRunning": true,
      "apiServer": {
        "url": "http://127.0.0.1:18642",
        "healthy": true
      },
      "appliedVersion": 7,
      "specHash": "sha256:..."
    }
  ],
  "resources": {
    "activeRuns": 2
  }
}
```

Java Center 根据心跳维护：

- `status`
- `last_seen_at`
- Adapter version
- Hermes version
- profile runtime 状态
- gateway health

如果心跳超时，Java 应将 instance 标记为 offline，不要继续向该 Adapter 发新 run。

## Adapter 对 Java 暴露的最小 API

如果采用模型 A，Adapter 应暴露 HTTP API 给 Java Center。

### Health

```http
GET /health
Authorization: Bearer <adapterAccessToken>
```

返回：

```json
{
  "status": "ok",
  "instanceId": "inst_01HX...",
  "adapterVersion": "0.1.0",
  "hermesVersion": "x.y.z"
}
```

### AgentSpec Plan

```http
POST /agents/plan
Authorization: Bearer <adapterAccessToken>
```

用途：生成计划，不落地。

### AgentSpec Apply

```http
POST /agents/apply
Authorization: Bearer <adapterAccessToken>
```

用途：创建或更新 profile、写 metadata、配置 API Server、必要时重启 gateway。

### Start Run

```http
POST /agents/{agentId}/runs
Authorization: Bearer <adapterAccessToken>
```

请求：

```json
{
  "agentRunId": "run_java_01HX...",
  "input": "请检查这个 PR",
  "instructions": "你是后端代码评审助手...",
  "conversationHistory": [],
  "sessionId": "room:r_10001:run:run_java_01HX"
}
```

Adapter 行为：

1. 根据 `agentId` 找到 profile。
2. 找到该 profile 的 Hermes API Server URL 和 key。
3. 调 Hermes `POST /v1/runs`。
4. 记录 `adapterRunId -> hermesRunId`。
5. 返回给 Java。

响应：

```json
{
  "adapterRunId": "arun_01HX...",
  "hermesRunId": "run_abc123",
  "status": "started"
}
```

### Run Events

```http
GET /agents/{agentId}/runs/{adapterRunId}/events
Authorization: Bearer <adapterAccessToken>
Accept: text/event-stream
```

Adapter 行为：

- 连接 Hermes `GET /v1/runs/{hermesRunId}/events`。
- 将 Hermes event 转换为 Adapter event。
- 保持 SSE 输出给 Java。

示例事件：

```text
data: {"event":"message.delta","adapterRunId":"arun_01HX...","delta":"正在检查"}

data: {"event":"tool.started","adapterRunId":"arun_01HX...","tool":"read_file"}

data: {"event":"run.completed","adapterRunId":"arun_01HX...","output":"检查完成"}
```

### Stop Run

```http
POST /agents/{agentId}/runs/{adapterRunId}/stop
Authorization: Bearer <adapterAccessToken>
```

Adapter 调 Hermes：

```http
POST /v1/runs/{hermesRunId}/stop
```

### Approval

```http
POST /agents/{agentId}/runs/{adapterRunId}/approval
Authorization: Bearer <adapterAccessToken>
```

请求：

```json
{
  "choice": "once"
}
```

Adapter 调 Hermes：

```http
POST /v1/runs/{hermesRunId}/approval
```

## 认证与安全

### Adapter 访问 Java

Adapter 使用 `adapterToken` 调 Java Center：

```http
Authorization: Bearer <adapterToken>
```

用于：

- bind 后心跳
- 状态上报
- 反向长连接认证
- 日志或事件回传

### Java 访问 Adapter

模型 A 中，Java Center 访问 Adapter 也需要 token。

可选方案：

1. Java 在 bind 响应中下发 `adapterAccessToken`，Adapter 保存并校验。
2. Java 和 Adapter 使用同一个 `adapterToken` 双向认证。
3. 使用 mTLS。

MVP 推荐方案 1 或 2；生产环境如跨网络或客户环境，建议 mTLS + token。

### Hermes API Server key

Adapter 内部访问 Hermes API Server 使用 profile-scoped `API_SERVER_KEY`。

该 key 不应暴露给 Java 前端。Java Center 可保存 key ref 或密文，但不要让浏览器直接持有。

推荐边界：

```text
Browser 不知道 Hermes API Server key
Java Center 不直接调用 Hermes API Server
Go Adapter 持有 profile-scoped API Server key
```

## 事件持久化责任

Hermes `/v1/runs` 不是 durable run store。Java Center 必须保存：

- Java `AgentRun`
- Adapter `adapterRunId`
- Hermes `hermesRunId`
- run 状态
- SSE 事件
- final output
- token usage
- error

Adapter 可以保存短期运行映射，但不应作为业务事实源。

推荐映射：

```text
Java AgentRun.id
  -> AdapterRun.id
    -> Hermes run_id
```

## 失败处理

### Adapter 离线

Java Center：

- 心跳超时后标记 offline。
- 新 run 直接失败或排队。
- 前端显示实例不可用。

### Hermes gateway 不健康

Adapter：

- `GET /health` 探测失败。
- 可尝试重启 gateway。
- 如果重启失败，返回 Java `runtime_unhealthy`。

### SSE 断开

Java Center：

- 已收到事件必须持久化。
- 可通过 Adapter 查询 run 当前状态。
- 不能假设 Hermes 能补发完整事件。

### Run stop 超时

Adapter：

- 调 Hermes stop。
- 若 stop 超时，返回 `stopping` 或 `stop_timeout`。
- Java Center 标记为 `cancelling`，后续靠 heartbeat / status reconcile。

## 最终建议

当前设计文档可以补充以下明确结论：

```text
MVP 通讯采用 HTTP/JSON + SSE。
Java Center 能访问 Adapter 时，由 Java 主动调用 Adapter。
Adapter 位于 NAT / 用户本机 / 客户内网时，采用 Adapter 主动连接 Java 的反向 WebSocket 或 gRPC stream。
配对流程只负责建立信任、注册 instance、下发 token 和确定通讯模式，不承担运行时消息传递。
Java Center 是 AgentRun 和事件的事实源；Adapter 是本机执行代理；Hermes API Server 是 profile-scoped runtime。
```

