# Hermes 集成方案总览

## 现状背景

当前团队希望将已有 Java Web 平台与 Hermes 打通。Java 平台承担用户对话、工作台、Agent 构建、权限控制和业务编排等职责。Hermes 则作为底层 agent runtime，负责 profile、gateway、run 执行和事件流输出。

团队最初默认选择 Java，是因为公司已经有十多年 Java 积累，并且权限体系、审计链路、后台治理和运维规范相对成熟。后续讨论中也评估过 Go 和 Python，但结论是：中心控制面应继续复用 Java 资产，宿主机侧 Adapter 则应使用 Go 实现。

Hermes Web UI 的代码被用作参考样本。它已经实现了：

- 通过 Hermes gateway 调用 `/v1/runs`
- 通过事件流读取 `/v1/runs/{runId}/events`
- 通过 Hermes CLI 管理 profile 和 gateway
- 通过 Socket.IO 实现多 agent 群聊
- 用 Hermes profile 区分不同 agent
- 用本地 SQLite 保存 room、message、agent 和上下文摘要

这些实现证明了基于 Hermes profile 构建 agent runtime 是可行的，但 Web UI 的实现更适合单机一体化部署，不适合直接复制到企业 Java 平台。

## 总体结论

推荐架构：

```text
Vue / Java Web UI
  -> Java Center
    -> Go Hermes Adapter
      -> Hermes Gateway
      -> Hermes CLI
```

职责边界：

- Java Center 管业务、权限、审计、AgentSpec、room、message、run 和编排
- Go Adapter 管宿主机绑定、心跳、本地 Hermes CLI、profile 落地、gateway 转发和健康检查
- Hermes Gateway 管实际 agent run 执行和事件流
- Hermes CLI 只由 Adapter 在 Hermes 本机调用

核心原则：

```text
Java 管 AgentSpec
Adapter 管转换和落地
Hermes 管执行
```

## 文档地图

### Hermes 集成方案

文件：`docs/hermes-integration-architecture.md`

说明：

- 描述 Java Center、Go Adapter、Hermes Gateway 的总体集成架构
- 区分消息流和控制流
- 说明为什么 Java 不应直接执行 Hermes CLI
- 给出多实例注册和宿主机绑定流程

关键结论：

- 消息运行时走 Hermes gateway
- profile、gateway 启停等控制命令通过 Adapter 本机执行 CLI
- Java 只调用 Adapter API，不直接操作 Hermes 本地环境

### Hermes 多 Agent 群聊编排方案

文件：`docs/hermes-group-chat-orchestration.md`

说明：

- 分析 Hermes Web UI 当前群聊实现
- 解释其 room、message、agent、profile 和 Socket.IO 模型
- 评估哪些设计可保留，哪些不适合照搬
- 给出 Java 体系下的群聊编排方案

关键结论：

- 保留 `room + agent + @mention + gateway run + context compression` 的业务模型
- 不照搬 Web UI 的内部 AgentClient 反连本机 Socket.IO 机制
- Java 应维护自己的 Agent、Room、Message、AgentRun 模型
- Hermes profile 只作为 agent runtime，不作为业务事实源

### Hermes 集成技术选型权衡

文件：`docs/hermes-technology-choice.md`

说明：

- 对 Java、Go、Python 的技术选型进行权衡
- 记录公司已有 Java 资产这一关键前提
- 比较 Java Center + Go Adapter、Go Center + Go Adapter、Python Center + Go Adapter 等方案

关键结论：

- 在公司已有成熟 Java 权限和治理体系的前提下，中心控制面保留 Java
- Go 更适合作为宿主机侧 Adapter
- Python 可用于 PoC，但不建议作为最终生产主栈
- 不建议全 Java，因为 Java Adapter 对宿主机侧过重

### Hermes Adapter AgentSpec 转换方案

文件：`docs/hermes-adapter-spec-conversion.md`

说明：

- 详细描述 Adapter 如何把 Java 下发的 AgentSpec 转换成 Hermes 可运行状态
- 定义 `AgentSpec -> NormalizedAgentSpec -> HermesProfilePlan -> Apply Operations` 流水线
- 说明 System Prompt、Skills、MCP、知识库、Tools、Model 的转换策略
- 给出 plan、apply、status、rollback API 建议

关键结论：

- Java 下发业务意图，不下发 Hermes `config.yaml` patch
- Adapter 是 AgentSpec 到 Hermes Runtime 的编译器
- Hermes profile 是运行时产物，不是业务事实源
- apply 过程必须支持 diff、backup、rollback、health check 和 appliedVersion

### Hermes API Server 日志 Trace ID 方案

文件：`docs-af/hermes-api-server-log-trace-id-plan.md`

说明：

- 调研 Hermes API Server 到 agent/tool/log 的日志链路现状
- 说明仅依赖 `X-Hermes-Session-Id` 时只能做会话级弱关联
- 建议通过上游传入的 `X-Request-Id` 做请求级日志关联
- 给出 logging context、API Server middleware 和 executor context 传播的实施方向

关键结论：

- 不改上游时，可以用 `upstream_trace_id + upstream_session_id -> hermes_session_id` 做弱关联
- 要精确到单次请求，需要把 `X-Request-Id` 注入 Hermes 日志
- 第一阶段不引入 OpenTelemetry，先打通文本日志链路

### docs-af 架构决策索引

文件：`docs-af/adr-index.md`

说明：

- 记录 `docs-af` 下集成方案相关的架构决策
- 当前包含 `ADR-001: API Server 日志链路使用 X-Request-Id 做请求级关联`
- 引用 Trace ID 调研与实施方案，便于后续实现和评审追溯

## 关键设计判断

### 1. Java 是事实源

Java 保存 Agent 的业务定义，包括：

- 角色
- system prompt
- skill 选择
- MCP 服务
- 知识库挂载
- 工具能力
- 版本
- 权限和可见性

Hermes profile 只是 Java AgentSpec 编译后的运行时产物。

### 2. Adapter 是转换器

Adapter 不只是请求代理。它需要负责：

- 创建 Hermes profile
- 读取当前 profile 状态
- 编译 AgentSpec
- 生成执行计划
- 写入配置和元数据
- 执行 Hermes CLI
- 重启或检测 gateway
- 记录 appliedVersion
- 失败回滚

### 3. Hermes 是执行层

Hermes 负责：

- profile 隔离
- gateway run
- tool 调用
- 事件流输出
- session 和用量记录

Java 不应直接读写 Hermes 本地目录，也不应直接远程执行 CLI。

### 4. 知识库先由 Java 检索

第一阶段不建议把知识库直接灌入 Hermes profile。知识库通常绑定用户权限、组织权限、文档 ACL 和审计，因此更适合 Java 侧先检索，再把检索结果注入 run context。

后续可以将知识库封装成 MCP tool，让 Hermes agent 自主调用。

### 5. Skill 和 Tool 需要做能力映射

Java 应表达业务意图，例如启用哪些 skill、是否允许 bash、是否允许 terminal。Adapter 再将这些能力映射成 Hermes 可理解的配置。

Java 不应依赖 Hermes 当前配置字段名。

## 推荐落地顺序

第一阶段：基础集成闭环

1. Java 生成实例绑定码
2. Go Adapter 完成绑定并上报心跳
3. Java 查询 Adapter 上的 Hermes profile 和 gateway 状态
4. Java 创建 AgentSpec
5. Adapter 创建 Hermes profile
6. Adapter 写 `.agent-platform.json`
7. Java 发起 run，system prompt 先通过 `instructions` 注入
8. Adapter 调用 Hermes gateway
9. Java 接收事件流并保存 run/message

第二阶段：AgentSpec 转换

1. Adapter 增加 `/agents/plan`
2. Adapter 增加 `/agents/apply`
3. 支持 skill enable/disable 转换
4. 支持 `config.yaml` 局部 patch
5. 支持 appliedVersion 和 specHash
6. 支持 backup 和 rollback

第三阶段：多 Agent 群聊

1. Java 实现 room、message、agent、agent run
2. 支持 `@agent` 解析
3. 支持同一 agent 串行队列
4. 支持不同 agent 并发
5. 支持 WebSocket 推送 room 事件
6. 支持上下文摘要和裁剪

第四阶段：高级能力

1. MCP 服务挂载
2. 知识库 MCP tool
3. 工具能力精细控制
4. run 取消、重试、超时
5. 成本统计和审计
6. 多实例迁移和漂移检测

## 当前最小可行方案

最小闭环应聚焦：

```text
Java AgentSpec
  -> Go Adapter apply
  -> Hermes profile
  -> Hermes gateway run
  -> Java 保存 run/message
```

第一版可以暂缓：

- 完整 MCP 挂载
- 知识库作为 tool
- 复杂工具权限
- agent 自动互相唤起
- 多 agent 工作流编排

第一版必须包含：

- AgentSpec version
- profileName 映射
- appliedVersion
- specHash
- profile metadata
- gateway health check
- Adapter apply 失败返回

## 风险和边界

需要避免：

- Java 直接执行 Hermes CLI
- Java 直接写 Hermes 本地文件
- Java 下发 Hermes config patch
- 前端直接感知 Hermes profile 和 gateway
- Hermes profile 成为业务事实源
- Adapter 承载业务权限和复杂编排
- 全量覆盖 `config.yaml`
- 依赖 active profile 做多 profile 操作

需要坚持：

- Java 保存 desired state
- Adapter 做声明式 apply
- Hermes profile 可重建
- run 可追踪
- 配置可版本化
- apply 可回滚
- drift 可检测

## 总结

这组方案的核心不是把 Hermes 接到 Java 后面，而是建立一个清晰的三层模型：

```text
Java Center = 业务事实源和编排层
Go Adapter = Hermes 本机控制和转换层
Hermes Runtime = agent 执行层
```

Hermes Web UI 提供了可参考的实现样本，但它是单体场景下的实现。企业 Java 平台应吸收它的业务模型，重做部署边界、事实源边界和转换机制。
