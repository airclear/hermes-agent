# Hermes 集成统一方案

## 背景与目标

当前团队希望把已有 Java Web 平台与 Hermes 打通，让用户可以在 Java 平台中创建、管理和调用多个 Hermes Agent。Java 平台已经承担用户体系、权限、组织、审计、工作台、Agent 构建和业务编排等职责；Hermes 则更适合作为底层 agent runtime，负责 profile 隔离、模型调用、工具调用、gateway run 和事件流输出。

前期已经形成了多份文档，分别讨论总体架构、Go Adapter 通讯、AgentSpec 转换、技术选型、多 Agent 群聊编排以及与 Hermes 当前实现的匹配度。这些文档方向基本一致，但内容存在重复，且部分表述没有完全对齐 Hermes 的实际实现，例如 API Server 的启用方式、run 状态持久化、`SOUL.md`、`mcp_servers`、toolset 和 skill 的真实模型。

本文的目标是把这些讨论收敛成一份可评审、可落地的统一方案：

- 明确 Java Center、Go Adapter 和 Hermes Runtime 的职责边界。
- 说明 Java 与 Adapter、Adapter 与 Hermes 之间如何通讯。
- 明确前端聊天主链路优先复用 OpenAI-compatible message / streaming 协议。
- 定义 AgentSpec 如何转换为 Hermes profile runtime。
- 给出群聊编排的业务模型和运行流程。
- 列出 MVP 到后续阶段的落地顺序。
- 修正原文档中与 Hermes 当前实现不一致或容易误解的点。

本文面向负责落地 Hermes 集成的 Java / Go / 平台工程师，以及参与技术方案评审的产品和架构同学。读完后，应能判断第一阶段该做什么、不该做什么，以及后续能力如何逐步扩展。

## 结论

推荐采用：

```text
Vue / Java Web UI
  -> Java Center
    -> Go Hermes Adapter
      -> Hermes API Server / Gateway
      -> Hermes CLI
```

核心边界：

- Java Center 是业务事实源，负责用户、权限、AgentSpec、Room、Message、AgentRun、审计和事件持久化。
- Go Adapter 是宿主机侧执行代理，负责绑定、心跳、profile 管理、gateway 生命周期、AgentSpec 转换、Hermes API Server 转发和健康检查。
- Hermes 是本机 agent runtime，负责 profile 隔离、模型调用、工具调用、run 执行和事件流输出。

一句话概括：

```text
Java 管业务，Adapter 管落地，Hermes 管执行。
```

## 设计原则

### Java 不直接控制 Hermes 本地环境

Java 不应直接执行 Hermes CLI、SSH 到宿主机、读写 Hermes 本地目录或依赖 active profile。所有本机操作都由 Adapter 在 Hermes 所在宿主机完成。

### Hermes profile 是运行时产物

一个 Java Agent 可以编译为一个 Hermes profile，但不能反向把 Hermes profile 当成业务 Agent。Java 只管理带 Adapter metadata 的 profile，不接管用户手工创建的 profile。

### Java 保存 run 和事件

Hermes `/v1/runs` 是执行接口，不是 durable run store。Java 必须保存自己的 `AgentRun`、标准化事件、最终回复、错误、用量和审计记录。Hermes `run_id` 只作为执行层 correlation id。

### 第一阶段少写 profile，少重启 gateway

MVP 阶段优先通过 `/v1/runs` 的 `instructions` 注入系统提示词和上下文，避免频繁写 `SOUL.md` 或重启 gateway。profile 持久化发布放到第二阶段。

## 技术选型

中心控制面保留 Java，因为团队已有成熟的 Java 权限、租户、审计、运维、后台治理和企业集成体系。重写到 Go 或 Python 会重建大量组织基础设施。

Adapter 使用 Go，因为它更适合作为宿主机侧常驻程序：

- 单二进制分发
- 启动快、资源占用低
- 便于执行本地命令和探测环境
- HTTP、SSE、WebSocket、反向连接实现成熟
- 更适合配对、心跳、进程监督和端口管理

Python 可用于 PoC，但不建议作为生产主栈。Java Adapter 也不推荐，宿主机侧过重。

## 目标架构

```text
Browser
  <-> Java Center
        - 用户、租户、权限
        - AgentSpec
        - Room / Message / AgentRun
        - 事件持久化和前端推送
        - 调用 Adapter API

Java Center
  <-> Go Hermes Adapter
        - 绑定和心跳
        - profile / gateway / API Server 管理
        - AgentSpec plan / apply / rollback
        - run / events / stop / approval 转发

Go Hermes Adapter
  <-> Hermes Runtime
        - profile-scoped Hermes CLI
        - profile-scoped API Server
        - Gateway run 和 SSE events
```

## 通讯模型

### 前端聊天主协议

Vue 对话窗口建议优先使用 OpenAI-compatible Chat Completions 协议，而不是一开始就自定义一套消息格式。很多开源 Chat UI 组件天然使用 OpenAI 的 `messages` 和 streaming chunk 格式，沿用这个协议可以显著减少前端和 Java 的转换成本。

推荐主链路：

```text
Vue OpenAI-style Chat UI
  -> Java OpenAI-compatible Chat API
    -> Go Adapter
      -> Hermes /v1/chat/completions
```

Java 对前端可以暴露类似接口：

```http
POST /api/agents/{agentId}/v1/chat/completions
```

请求体保持 OpenAI Chat Completions 形态：

```json
{
  "model": "agent-10001",
  "messages": [
    {
      "role": "user",
      "content": "帮我检查这个接口设计"
    }
  ],
  "stream": true
}
```

Java 不需要深度转换 `messages`，只负责：

- 鉴权：用户是否能访问目标 agent。
- 路由：`agentId -> instanceId -> adapter -> profileName`。
- 上下文补充：必要时追加 system / developer instructions。
- 持久化：保存会话、消息、最终回复和审计信息。
- 转发：把 OpenAI-style 请求交给 Adapter。
- 流式返回：尽量把 OpenAI-style SSE chunks 透传给 Vue。

Adapter 再找到目标 profile 的 Hermes API Server，并调用：

```http
POST /v1/chat/completions
```

这样前端可以复用 OpenAI 生态组件，Java 仍然保留权限、路由、审计和业务持久化边界。

`/v1/runs` 不建议作为第一版普通聊天 UI 的唯一主链路。它更适合承接工具过程、approval、stop、run status 和结构化生命周期事件。实际落地时可以采用“双通道”：

```text
聊天主消息：OpenAI-compatible /v1/chat/completions
执行态事件：Hermes /v1/runs + /events
```

第一阶段如果只做普通对话，优先走 Chat Completions。等需要展示工具调用过程、审批、取消、状态恢复或多 Agent 独立执行状态时，再引入 `/v1/runs`。

### MVP：Java 主动访问 Adapter

适用于 Java Center 和 Adapter 在同一内网、Kubernetes、VM 或私有云环境中，Adapter 有稳定可访问地址。

```text
Java Center --HTTP/JSON--> Go Adapter
Java Center <--SSE-------- Go Adapter
Go Adapter  --HTTP/SSE---> Hermes API Server
```

控制通道使用 HTTP/JSON，覆盖绑定、心跳、profile、gateway、AgentSpec、chat completion、run、stop、approval 等操作。

事件通道使用 SSE，Adapter 将 Hermes SSE 转换为 Adapter/Java 可理解的业务事件。前端是否用 WebSocket 由 Java Center 决定。

### 第二阶段：Adapter 反向连接 Java

当 Adapter 部署在用户本机、客户内网或 NAT 后面，Java Center 无法主动访问 Adapter 时，再引入反向 WebSocket 或 gRPC stream。

该模式需要额外设计 command id、ack、retry、timeout、离线队列、事件游标和断线恢复，不建议作为第一版默认方案。

## 配对与实例绑定

配对只负责建立信任关系，不承担运行时消息传递。

目标关系：

```text
Java tenant / user / workspace
  -> Hermes instance_id
    -> Adapter identity
      -> profile / gateway / API Server runtime
```

推荐流程：

1. Java Center 生成短期 pairing code。
2. 用户在 Hermes 宿主机安装并启动 Adapter。
3. Adapter 携带 pairing code 调 Java Center bind API。
4. Java 校验后生成 `instance_id` 和 `adapter_token`。
5. Adapter 本机保存必要凭证。
6. Adapter 开始心跳，上报 Hermes 版本、Adapter 版本、profile 状态和资源状态。

Adapter 本机不保存 Java 用户密码、业务 token 或知识库凭证。业务凭证通过 secret reference 下发，由 Adapter 按需渲染到本机 secret store 或 profile `.env`。

## Profile 与 API Server 管理

每个 managed profile 都需要独立管理：

- profile name
- API Server port
- API Server key
- gateway pid / health
- applied version
- spec hash
- last applied time

多 profile 并发时，Adapter 必须显式使用 profile-scoped 命令，例如 `hermes -p <profile>`，不能依赖 `hermes profile use` 这种 active profile 语义。

Hermes runtime API 来自 `api_server` gateway platform，不是所有 gateway 默认暴露的通用接口。Adapter 需要为目标 profile 显式启用 API Server，配置独立端口和 key，并通过健康检查确认可用。

建议 Adapter metadata：

```json
{
  "managedBy": "java-agent-platform",
  "agentId": "agent_10001",
  "profileName": "agent-10001",
  "appliedVersion": 7,
  "specHash": "sha256:...",
  "apiServer": {
    "host": "127.0.0.1",
    "port": 18642,
    "keyRef": "adapter-secret://..."
  },
  "lastAppliedAt": "2026-05-09T19:24:50+08:00"
}
```

## AgentSpec 转换

Java 下发业务意图，不下发 Hermes `config.yaml` patch。Adapter 负责把 AgentSpec 编译成 Hermes profile runtime。

推荐流水线：

```text
AgentSpec
  -> Normalize
  -> Read HermesProfileState
  -> Compile HermesProfilePlan
  -> Diff
  -> Backup
  -> Apply
  -> Restart / Reload if needed
  -> Health Check
  -> Record Applied Metadata
```

### MVP AgentSpec

第一阶段先冻结一个小模型：

```json
{
  "agentId": "agent_10001",
  "version": 7,
  "profileName": "agent-10001",
  "systemPrompt": "...",
  "runtime": {
    "provider": "openai",
    "model": "gpt-4.1"
  },
  "toolsets": ["file", "terminal", "web", "skills"],
  "metadata": {}
}
```

暂缓复杂 skill enable/disable、知识库 profile 化、MCP、细粒度工具权限和复杂回滚。

### System Prompt

MVP：

```text
AgentSpec.systemPrompt -> /v1/runs instructions
```

稳定后：

```text
AgentSpec.systemPrompt -> profile/SOUL.md
```

注意 Hermes 使用 `SOUL.md`，不是 `soul.md`。

### Tools

工具能力应映射到 Hermes toolset，而不是抽象的 `bash`、`filesystem` 字段。

推荐表达：

```json
{
  "capabilities": {
    "toolsets": ["file", "terminal", "web", "skills"],
    "disabledToolsets": ["browser", "cronjob"]
  }
}
```

常见映射：

- `shell` -> `terminal`
- `filesystem.read/write` -> `file`
- `codeSandbox` -> `code_execution`
- `webSearch` -> `search` 或 `web`
- `skillLibrary` -> `skills`

toolset 只控制工具是否暴露，不等于完整安全沙箱。租户级安全仍依赖部署隔离、工作目录隔离、审批策略和 Adapter 策略。

### Skills

不要把 skills 简化成 `skills.enabled -> skills.disabled`。Hermes skill 是 `skills/` 目录中的指令资产，通常通过 slash command、skills 工具或运行时指令加载，不是简单开关列表。

建议区分：

- `installedSkills`：profile 中需要存在的 skill 资产。
- `runSkills`：本次 run 需要注入或要求 agent 使用的 skill。

MVP 可将选中 skill 的关键指令编译进 `instructions`，或启用 `skills` toolset 让 agent 自主查看。

### MCP

MCP 配置应写入 profile `config.yaml` 顶层 `mcp_servers`，不是 `mcp.json`。

```yaml
mcp_servers:
  gitlab:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-gitlab"]
    env:
      GITLAB_TOKEN: "..."
```

MCP server 增删通常需要 agent/gateway 重建或 reload。第一版建议重启 profile gateway，行为更可预测。对 `npx -y`、`uvx` 等运行时下载命令需要供应链白名单。

### Model

模型配置不只是 `model.default`，还涉及 provider、api key、base url、api mode、fallback、credential pool 等。Java 传给 `/v1/runs` 的 `model` 字段不应被假定为真实模型覆盖。

AgentSpec 应区分：

- `model.provider`
- `model.name`
- `model.baseUrl`，仅自定义 provider 需要
- `credentialRef`
- 可选 reasoning / service tier

Adapter apply 前至少验证目标 provider 凭证可用。

### Knowledge

第一阶段不建议把知识库灌进 Hermes profile。知识库通常绑定 ACL、租户、审计和召回策略，更适合 Java 先检索，再把结果注入 run context。

后续如果需要 agent 自主检索，可以做 Java Knowledge MCP Server，再由 Adapter 写入 `mcp_servers`。

## Adapter API

建议最小 API：

```http
POST /bind
GET /health
GET /profiles
POST /profiles
GET /profiles/{profileName}
POST /profiles/{profileName}/gateway/start
POST /profiles/{profileName}/gateway/stop
POST /profiles/{profileName}/gateway/restart
GET /profiles/{profileName}/gateway/health

POST /agents/plan
POST /agents/apply
GET /agents/{agentId}/status
POST /agents/{agentId}/rollback

POST /agents/{agentId}/runs
GET /agents/{agentId}/runs/{adapterRunId}
GET /agents/{agentId}/runs/{adapterRunId}/events
POST /agents/{agentId}/runs/{adapterRunId}/stop
POST /agents/{agentId}/runs/{adapterRunId}/approval
```

运行映射：

```text
Java AgentRun.id
  -> AdapterRun.id
    -> Hermes run_id
```

Java 尽量通过 `agentId` 调 Adapter，不直接拿 `profileName` 调 Hermes。Adapter 内部维护 `agentId -> profileName -> apiServerUrl/key`。

## Run 与事件处理

普通聊天主链路优先保持 OpenAI-compatible 格式：

1. Vue 调 Java `/api/agents/{agentId}/v1/chat/completions`。
2. Java 保存用户消息，完成鉴权和 agent 路由。
3. Java 将 OpenAI-style request 转给 Adapter。
4. Adapter 调目标 profile 的 Hermes `/v1/chat/completions`。
5. Hermes 返回 OpenAI-style streaming chunks。
6. Adapter / Java 尽量原样透传 SSE 给 Vue。
7. Java 保存最终 assistant message 和审计信息。

这种路径适合复用现成聊天 UI 组件，也能避免 Java 在第一版承担复杂协议转换。

需要结构化执行态时，再使用 `/v1/runs`：

Start Run：

1. Java 创建 `AgentRun`。
2. Java 调 Adapter `/agents/{agentId}/runs`。
3. Adapter 找到 profile 和 API Server。
4. Adapter 调 Hermes `POST /v1/runs`。
5. Adapter 返回 `adapterRunId` 和 `hermesRunId`。
6. Java 订阅 Adapter SSE。
7. Java 持久化事件并推送前端。

建议 Java 标准化事件：

- `agent_run.started`
- `agent_run.message_delta`
- `agent_run.tool_started`
- `agent_run.tool_completed`
- `agent_run.approval_requested`
- `agent_run.approval_responded`
- `agent_run.completed`
- `agent_run.failed`
- `agent_run.cancelled`

SSE 断开后，Java 只能依赖自己已保存的事件和 Adapter 的当前状态查询，不能假设 Hermes 会补发完整历史事件。

## Approval 与危险操作

MVP 就应支持 approval，否则 terminal、file、code execution 等工具可能让 run 卡住。

流程：

1. Hermes SSE 产生 approval request。
2. Adapter 转成 `agent_run.approval_requested`。
3. Java 保存 run 状态为 `waiting_for_approval`。
4. 前端展示 `once`、`session`、`always`、`deny` 等选择。
5. Java 调 Adapter approval API。
6. Adapter 调 Hermes approval endpoint。

## 群聊编排

Java 侧应维护独立业务模型，而不是直接把 Hermes profile 暴露给前端。

推荐模型：

```text
Agent
- agent_id
- display_name
- capabilities
- instance_id
- profile_name
- status

Room
- room_id
- title
- owner_id

RoomAgent
- room_id
- agent_id

Message
- message_id
- room_id
- sender_type: user | agent | system
- sender_id
- content
- mentions

AgentRun
- run_id
- room_id
- agent_id
- instance_id
- profile_name
- adapter_run_id
- hermes_run_id
- status
```

消息流程：

1. 用户发送消息。
2. Java 保存用户消息。
3. Java 解析 `@agent`。
4. Orchestrator 找到目标 agent。
5. Java 创建 AgentRun。
6. Java 调 Adapter run API。
7. Java 消费事件并推送 room。
8. 完成后保存 agent 回复消息。

上下文不应直接塞完整 room 历史。建议按目标 agent 构造：

- agent system prompt
- room 摘要
- 最近 N 条消息
- 当前用户消息
- 与该 agent 相关的历史输出
- 其他 agent 的关键结论

并发策略：

- 同一 room 内同一 agent 默认串行。
- 不同 agent 可以并发。
- 队列积压时可取消或合并过期任务。
- 用户可取消 pending 或 running run。

不要照搬单机 Web UI 的进程模型，例如 agent 反连本机 Socket.IO、本地 SQLite 作为主存储、前端直接感知 profile/gateway 等。

## 分阶段落地

### 第一阶段：profile + API Server run 闭环

目标：用户在 Java 页面发起一次对话，Hermes profile 执行一次，Java 保存最终回复。普通聊天优先使用 OpenAI-compatible Chat Completions；需要执行态时再补 `/v1/runs`。

范围：

1. Adapter bind、token、heartbeat。
2. Adapter 创建 managed profile。
3. Adapter 为 profile 配置 API Server port/key。
4. Adapter 启动 profile gateway。
5. Java 暴露 OpenAI-compatible chat completions facade。
6. Java 保存 conversation/message/final assistant content。
7. Java 调 Adapter chat completions。
8. Adapter 调 Hermes `/v1/chat/completions`。
9. Java / Adapter 尽量透传 streaming chunks 给 Vue。
10. 如第一版需要工具过程或审批，再支持 `/v1/runs`、stop 和 approval。

暂缓 MCP、复杂 skills、知识库 MCP、多 agent 自动互相唤起、profile prompt 持久化和复杂 rollback。

### 第二阶段：AgentSpec apply

目标：AgentSpec 编译为 profile runtime，支持版本化发布。

范围：

- `/agents/plan`
- `/agents/apply`
- `/agents/{id}/status`
- `/agents/{id}/rollback`
- `appliedVersion`
- `specHash`
- metadata
- toolsets
- model provider/name
- API Server port/key

第二批再支持 `SOUL.md`、`mcp_servers`、`.env` secret rendering、gateway restart/drain、drift detection。

### 第三阶段：群聊编排

目标：Java 成为 room 和 run 的事实源。

范围：

- Room / RoomAgent / Message / AgentRun
- `@agent` 解析
- 同 room 同 agent 串行队列
- 不同 agent 并发
- Java context builder
- 前端 WebSocket 推送 room 事件

### 第四阶段：高级能力

- Java Knowledge MCP Server
- 工具能力细粒度策略
- 多实例迁移
- 成本统计
- 审计报表
- 自动路由和多 agent 工作流
- 漂移检测和发布灰度

## 主要风险与修正点

- API Server 必须 profile-scoped 启用，独立端口和 key，不能假设 gateway 默认有统一 `/v1/*`。
- `/v1/runs` 不是 durable run store，Java 必须保存 run 和事件。
- 使用 `SOUL.md`，不是 `soul.md`。
- MCP 写入 `config.yaml` 顶层 `mcp_servers`，不是泛泛的 `mcp.json`。
- Tools 映射到 Hermes toolset，不是 `bash/filesystem` 这类未对齐字段。
- Skills 不要按 `enabled -> disabled` 简化处理。
- 不依赖 active profile，所有操作显式 profile scoped。
- Adapter patch YAML 必须使用结构化 parser、base hash、文件锁和原子写。
- Gateway restart 会丢失进程内 run stream，apply plan 要区分是否需要 restart。
- Java 前端不能直接持有 Hermes API Server key。

## 最终判断

这套方案可以落地，但前提是不要把 Hermes 当成企业级多租户任务编排系统。Hermes 更适合作为强大的本机 agent runtime。Java Center 和 Go Adapter 需要补齐实例治理、权限、审计、任务持久化、断线恢复、profile 发布和运行时监督。

守住边界后，推荐路线是先跑通最小闭环，再逐步把 AgentSpec 编译、MCP、知识库和群聊编排纳入体系。
