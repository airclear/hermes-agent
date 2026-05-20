# Hermes 多 Agent 群聊编排方案

## 背景

当前希望在 Java 体系中支持类似 Hermes Web UI 的群聊能力：用户在一个对话界面中通过 `@agent` 唤起不同 agent，让它们基于各自能力和上下文执行任务。

底层集成对象是 Hermes。现阶段多个 agent 的运行时差异主要来自 Hermes profile，即不同 profile 承载不同配置、模型、工具和身份。

本文目标是评估 Hermes Web UI 当前做法，并给出更适合 Java 体系、多实例部署和宿主机 Adapter 模式的实现方案。

## Web UI 当前做法

Hermes Web UI 的群聊功能可以概括为：

- 前端通过 Socket.IO 加入群聊房间
- 服务端维护 room、message、member、room agent 和上下文摘要
- 每个 room agent 对应一个 Hermes profile
- 服务端为 room 中的 agent 创建内部 AgentClient
- AgentClient 以 Socket.IO 客户端身份加入同一个房间
- 用户消息进入房间后，服务端解析 `@agentName`
- 被提及的 agent 使用对应 profile 调用 Hermes gateway
- Hermes gateway 返回 run 事件流，服务端收集输出
- run 完成后，agent 将回复作为一条新消息写回房间

这个实现本质是一个单体内的群聊编排器。Socket.IO 负责房间实时事件，Hermes gateway 负责 agent 执行，SQLite 负责本地持久化。

## Web UI 做法的优点

- 模型直观：一个 agent 绑定一个 Hermes profile
- 前端简单：前端只关心房间、消息和实时事件
- 服务端集中处理 `@mention`，Hermes 调用细节不泄漏给前端
- 支持 room 级历史消息和上下文摘要
- 同一个 agent 被连续提及时有简单队列，避免重复并发
- agent 输出最终回写到 room，形成完整对话记录

这些设计值得保留，尤其是 room/message/agent/run 的业务建模方式。

## Web UI 做法的限制

Web UI 的实现适合单机一体化部署，不适合直接照搬到 Java 平台。

主要限制：

- 它假设服务端、Hermes gateway、profile 管理和本地数据库都在同一部署边界附近
- AgentClient 会反连本机 Socket.IO，这种模式在分布式 Java 体系中没有必要
- 本地 SQLite 不适合多实例、多租户和集群部署
- profile 基本直接暴露为 agent，长期会把业务身份和 Hermes 运行时身份绑定过死
- run 输出是完成后一次性回写，流式体验和中途取消能力需要额外设计
- 跨 profile 的 session 清理、active profile、gateway 状态在多实例场景中会变复杂

因此 Java 体系应吸收它的业务模型，而不是复制它的进程模型。

## 推荐目标架构

推荐结构：

```text
Vue / Java Web UI
  -> Java Conversation Service
    -> Agent Orchestrator
      -> Go Hermes Adapter
        -> Hermes Gateway / Hermes CLI
```

### Java Conversation Service

职责：

- 管理 room、message、member
- 管理业务 agent
- 解析 `@agent`
- 创建 agent run
- 维护权限、审计、状态和失败记录
- 向前端推送实时事件

### Agent Orchestrator

职责：

- 将业务 agent 映射到 Hermes 运行时
- 根据 `instance_id + profile_name` 选择目标 Adapter
- 控制同一 agent 的并发和队列
- 构造 agent 上下文
- 聚合 Hermes 事件并转换为业务事件

### Go Hermes Adapter

职责：

- 部署在 Hermes 所在宿主机或同一容器环境
- 本地执行 Hermes CLI
- 转发 Hermes gateway 请求
- 上报实例健康状态
- 对 Java 暴露稳定 API

### Hermes Runtime

职责：

- profile 承载 agent 的运行时配置
- gateway 执行 `/v1/runs`
- gateway 暴露 `/v1/runs/{runId}/events`

## 核心领域模型

Java 侧不建议直接把 profile 当成业务 agent，而应定义独立 agent：

```text
Agent
- agent_id
- display_name
- description
- capabilities
- instance_id
- profile_name
- status
```

群聊相关模型：

```text
Room
- room_id
- title
- owner_id
- created_at

RoomAgent
- room_id
- agent_id
- joined_at

Message
- message_id
- room_id
- sender_type: user | agent | system
- sender_id
- content
- mentions
- created_at

AgentRun
- run_id
- room_id
- agent_id
- instance_id
- profile_name
- hermes_run_id
- status
- started_at
- completed_at
```

这样 Java 业务层依赖 `agent_id`，底层可以自由切换 profile、迁移实例或调整部署方式。

## 消息执行流程

用户发送消息：

1. 前端将消息发送到 Java
2. Java 保存用户消息
3. Java 解析 `@agent`
4. Agent Orchestrator 找到目标 agent
5. Java 创建 AgentRun
6. Java 调用 Go Adapter 的 run API
7. Adapter 调用对应 Hermes gateway
8. Hermes 返回 run 事件流
9. Java 将事件转换为 room 事件推给前端
10. 完成后 Java 保存 agent 回复消息

如果一条消息同时提及多个 agent，可以为每个 agent 创建独立 AgentRun，并按策略并发或串行执行。

## 上下文策略

不建议把整个 room 历史直接传给 Hermes。

推荐每次为目标 agent 单独构造上下文：

- agent 自身系统提示词
- room 的简短摘要
- 最近 N 条消息
- 当前被提及的用户消息
- 与该 agent 相关的历史输出
- 必要时附加其他 agent 的关键结论

上下文摘要应由 Java 侧统一管理，也可以通过 Adapter 调用 Hermes 做摘要生成。

## 事件推送策略

前端到 Java 可以采用：

- WebSocket：适合房间、在线状态、typing、取消任务、多用户协作
- SSE：适合单向输出流，复杂度更低

Java 到 Adapter 可以采用：

- HTTP：控制命令
- SSE：Hermes run 事件流
- gRPC streaming：如果团队已有 gRPC 基础设施

建议第一版使用 WebSocket 连接前端，Java 到 Adapter 使用 HTTP + SSE。

## 并发和队列

Web UI 当前对同一个 agent 做了简单队列。Java 体系也应保留这个约束。

建议策略：

- 同一 room 内同一 agent 默认串行执行
- 不同 agent 可以并发执行
- 同一 agent 的新消息可以排队
- 队列积压时可只保留最新任务，避免过期任务继续执行
- 用户应能取消 pending 或 running 的 AgentRun

## 取舍评估

### 保留 Web UI 的设计

- room、message、agent、run 的业务建模
- `@agent` 路由
- profile 作为 agent runtime
- 上下文压缩
- per-agent 队列
- agent 输出回写 room

这些设计经过 Web UI 验证，适合作为 Java 体系的产品行为基础。

### 调整 Web UI 的设计

- 将 Socket.IO 内部 AgentClient 改为 Java 侧 Orchestrator
- 将 SQLite 改为中心数据库
- 将 profile 直接暴露改为 agent 到 profile 的映射
- 将本地 GatewayManager 改为 Go Adapter 实例注册
- 将完成后一次性回复改为可选流式输出

这些调整是为了适配多实例、分布式部署和中心化治理。

### 不建议照搬

- agent 反连本机 Socket.IO
- Java 直接执行 Hermes CLI
- 前端直接感知 Hermes profile 和 gateway
- 把 Hermes session 当成群聊主存储
- 在中心服务里直接操作 Hermes 本地文件

这些做法会让部署边界、权限边界和故障边界变得模糊。

## 最小可行版本

第一阶段只做以下能力：

1. Java 维护 room、message、agent、agent run
2. Go Adapter 支持 run、events、health
3. agent 绑定 `instance_id + profile_name`
4. 用户消息支持 `@agent`
5. 被提及 agent 单独执行一次 Hermes run
6. run 输出回写 room
7. 前端通过 WebSocket 接收 room 事件

暂不做：

- agent 自动互相唤起
- 复杂工作流编排
- 多 agent 自动辩论
- 跨 room 长期记忆

## 后续增强

- planner / coder / reviewer 固定工作流
- 多 agent 并发执行和结果聚合
- room 级长期摘要
- agent 能力标签和自动路由
- run 取消、重试、超时控制
- 审计日志和成本统计
- agent 执行权限隔离

## 结论

Hermes Web UI 的群聊实现适合作为产品原型参考。它证明了 `room + profile agent + @mention + gateway run + context compression` 这条路径可行。

Java 体系应采用同样的业务抽象，但重做工程架构：

- Java 负责群聊业务和编排
- Go Adapter 负责宿主机侧 Hermes 控制
- Hermes profile 作为 agent runtime
- Hermes gateway 负责实际 run 执行

这样既保留 Web UI 已验证的交互模型，又能支撑多实例、多租户、权限审计和长期扩展。

