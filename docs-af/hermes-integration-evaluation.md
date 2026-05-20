# Hermes 集成文档评估报告

评估时间：2026-05-09  
评估对象：

- `hermes-integration-architecture.md`
- `hermes-adapter-spec-conversion.md`
- `hermes-group-chat-orchestration.md`
- `hermes-integration-summary.md`
- `hermes-technology-choice.md`

读者：负责 Hermes 集成落地的 Java / Go / 平台工程师，以及做技术方案评审的人。

评估目标：判断现有集成文档是否贴合 Hermes 当前实现，识别不能直接落地的点，并给出更稳的落地建议。

## 总体结论

现有方案的大方向是对的：Java 做业务事实源和编排，宿主机侧 Adapter 做本机控制，Hermes profile / gateway / API Server 做执行层。这个分层符合 Hermes 的实现边界，也避免了 Java 直接操作 Hermes 本地目录和直接远程执行 CLI 的高风险做法。

但文档里有几类需要修正的硬问题：

1. `/v1/runs` 主线是存在的，但它属于 `api_server` gateway platform，不是所有 gateway 默认天然暴露的通用接口。必须显式启用 API Server，并为每个 profile 分配独立端口和 key。
2. `/v1/runs` 的 run 状态和 SSE 队列主要是进程内状态，不是 durable run store。Java 不能把 Hermes run 当作自己的长期任务事实源。
3. 文档里的 `soul.md` 文件名不符合 Hermes 实现。Hermes 使用 `SOUL.md`。
4. 文档把 skills 表达成 `skills.disabled`，这不符合当前 Hermes toolset / skill 机制的主路径。Hermes 配置里真正影响工具暴露的是 `toolsets`、`platform_toolsets.<platform>`、`agent.disabled_toolsets`，skills 本身是 `skills/` 目录中的指令文档，通过 skill 工具或 slash command 加载，不是单纯开关列表。
5. MCP 的配置位置应是 profile `config.yaml` 顶层 `mcp_servers`，不是泛泛的 `mcp.json`。MCP 工具发现需要 agent / gateway 重新初始化或 reload；文档里的“写配置后 restart / reload gateway”方向正确，但要落到 Hermes 的实际机制。
6. Tool 能力映射目前过粗。Hermes 没有文档里那种 `bash -> bash capability` 的一一映射；应映射到 toolset 和具体工具名，例如 `terminal` toolset、`file` toolset、`code_execution` toolset、`browser` toolset。
7. 多 profile 多 gateway 可以落地，但 active profile 不能作为多 profile 操作依据。Adapter 必须用 `hermes -p <profile>` 或 profile 专属环境启动/管理 gateway。
8. API Server 相关文档存在 Hermes 自身文档不一致：用户文档一处写 `config.yaml` 尚不支持 API Server，但代码和 Open WebUI 文档都已使用 config/env 桥接。Adapter 应以实际代码为准，并做兼容处理。

下面是逐项评估。

## 与 Hermes 当前实现吻合的部分

### Java Center + Go Adapter + Hermes Runtime 分层

结论：可行，且是正确方向。置信度：高。

Hermes 的 profile、gateway、API Server、MCP、本地工具和状态文件都强依赖 `HERMES_HOME` 和本机进程环境。Java 直接跨容器执行 CLI 或写 Hermes 目录会把部署边界、权限边界和失败边界混在一起。现有文档提出的 Go Adapter 本机化控制面是合理的。

建议保留：

- Java 保存 AgentSpec、权限、审计、room、message、AgentRun。
- Adapter 管 profile 创建、配置落地、gateway 启停、健康检查、API Server 代理。
- Hermes 只做执行层，不做业务事实源。

### profile 作为 agent runtime

结论：可行，但不能把 Hermes profile 反向等同于业务 agent。置信度：高。

Hermes profile 是独立 `HERMES_HOME`，包含 `config.yaml`、`.env`、`SOUL.md`、sessions、skills、cron、logs、gateway pid/state 等。一个 Java Agent 编译到一个 Hermes profile 是合理的。

文档里“Java Agent -> Hermes Profile，但不要反向假设 Hermes Profile -> Java Agent”的判断正确。Adapter 应只管理带元数据的 profile，不接管用户手工创建的 profile。

### API Server `/v1/runs`

结论：文档假设基本成立，但需要补充启用条件和限制。置信度：高。

Hermes 当前有 `gateway/platforms/api_server.py`，实现了：

- `POST /v1/runs`
- `GET /v1/runs/{run_id}`
- `GET /v1/runs/{run_id}/events`
- `POST /v1/runs/{run_id}/approval`
- `POST /v1/runs/{run_id}/stop`
- `GET /health`
- `GET /health/detailed`
- `GET /v1/capabilities`
- OpenAI-compatible `/v1/chat/completions` 和 `/v1/responses`

所以 Java / Adapter 通过 API Server 发起 run、订阅 SSE、停止 run 的路径是成立的。

需要修正文档说法：这不是“gateway 默认就有的统一 `/v1/*` 能力”，而是 gateway 的 `api_server` platform。必须在目标 profile 的 `.env` / config 桥接中启用 `API_SERVER_ENABLED=true`，配置 `API_SERVER_PORT`、`API_SERVER_KEY`，然后启动该 profile 的 gateway。

## 不符合 Hermes 实现或需要修正的点

### 1. `soul.md` 应改为 `SOUL.md`

结论：现有文档写错文件名。置信度：高。

Hermes profile 的身份指令文件是 `SOUL.md`，不是 `soul.md`。profile 创建和 clone 逻辑也围绕 `SOUL.md` 处理。

影响：

- Adapter 如果按 `soul.md` 写入，Hermes 不会按预期加载该身份文件。
- Java 以为已经更新系统提示词，但实际 gateway 使用旧的 `SOUL.md` 或默认 prompt。

建议：

- 所有文档和 plan operation 中把 `soul.md` 改成 `SOUL.md`。
- Adapter metadata 可以记录 `systemPromptSource`，例如 `runtime_instructions` 或 `SOUL.md`。
- MVP 阶段优先使用 `/v1/runs` 的 `instructions` 字段，稳定后再写 `SOUL.md`。

### 2. `/v1/runs` 不是 durable run store

结论：Java 必须自己保存 AgentRun 和事件，不应依赖 Hermes run 状态长期存在。置信度：高。

`APIServerAdapter` 的 active run streams、active agents、active tasks、run statuses 主要保存在 adapter 进程内。代码里有并发上限和 TTL：

- 最大并发 run 数默认 10。
- orphaned run stream 有 TTL。
- terminal run status 只保留一段时间。

影响：

- gateway 重启后，Java 不能指望 `GET /v1/runs/{run_id}` 继续返回完整状态。
- SSE 断线后是否能补齐事件取决于 Java 自己是否已持久化。
- 对审计、成本、失败重试、用户可见状态来说，Hermes run id 只能作为执行层 correlation id。

建议：

- Java 的 `AgentRun` 是唯一事实源。
- Java 在发起 run 前创建自己的 `agent_run_id`。
- 调 Hermes 时传 `session_id` 为 Java 可控 ID，例如 `room:<roomId>:run:<agentRunId>`。
- Java 消费 SSE 后立即持久化标准化事件。
- `hermes_run_id` 只作为外部执行 ID 字段。

### 3. API Server 启用和配置必须 profile-scoped

结论：文档说“独立 gateway / 独立 profile”是对的，但接口设计还不够落地。置信度：高。

Hermes profile 是独立 home。多 profile 同时跑 API Server 时，每个 profile 必须有不同端口。官方文档也示范了类似：

- `hermes -p alice config set API_SERVER_ENABLED true`
- `hermes -p alice config set API_SERVER_PORT 8643`
- `hermes -p bob config set API_SERVER_PORT 8644`

影响：

- 如果 Adapter 对多个 profile 启动 gateway 但复用默认 `8642`，会端口冲突。
- 如果用 sticky active profile 操作，会把配置写到错误 profile。
- 如果 API key 复用，Java 侧实例隔离和撤权会变差。

建议：

- Adapter 为每个 managed profile 分配并持久化 `apiServerPort` 和 `apiServerKey`。
- 所有本地命令都使用 `hermes -p <profile> ...`，不要依赖 active profile。
- `gateway_url` 应从 Adapter metadata / health probe 得出，不要由 Java 猜测。
- `GET /instances/{id}/profiles` 返回每个 profile 的 `api_server_enabled`、`port`、`gateway_running`、`health`。

### 4. profile create / switch / delete 需要避开 active profile 语义

结论：文档里的 `/profiles/{name}/switch` 不适合作为多实例运行时核心接口。置信度：中高。

Hermes 有 `hermes profile use <name>`，但它是 sticky default，用于改变默认 profile。多 agent / 多 profile 并发运行时，不应该通过切换 active profile 来做操作。

影响：

- 并发请求可能互相污染目标 profile。
- Adapter 常驻进程如果依赖 active profile，行为不可预测。
- Java 的 profile switch API 容易误导前端，以为切换 profile 是运行时路由方式。

建议：

- 删除或弱化 `/profiles/{name}/switch`。
- 所有操作显式带 `profileName`。
- Adapter 内部使用 profile-scoped command：`hermes -p <profile> ...`。
- 如果需要“默认 profile”，只作为用户偏好，不作为执行路由。

### 5. Skills 转换策略不符合 Hermes 主实现

结论：`installedSkills - enabledSkills = disabledSkills` 这个模型需要重做。置信度：高。

文档认为 Java 下发 `skills.enabled`，Adapter 扫描 installed skills 后写 `skills.disabled`。但 Hermes 当前默认配置里没有这种核心 `skills.disabled` 运行时模型。Hermes 的 skill 是 `skills/` 目录下的 `SKILL.md` 指令资产，常见使用方式包括：

- CLI slash command 加载 skill 文档。
- `skills_list` / `skill_view` / `skill_manage` 工具让 agent 浏览和管理 skill。
- 可通过 toolset 控制是否暴露 `skills` 工具。
- skill frontmatter / config 可参与 setup 和加载，但不是简单的 enabled/disabled list。

影响：

- Adapter 写 `skills.disabled` 大概率不会达到“只启用这些 skill”的效果。
- 把 skill 当成工具开关，会混淆“可调用工具”和“可注入指令资产”。
- 如果 Java 希望 agent 每次具备某些 skill，仅安装 skill 不等于自动加载到本次 run。

建议：

- 第一版不要做 `skills.enabled -> skills.disabled` 转换。
- 把 AgentSpec 的 skill 分成两类：
  - `installedSkills`：需要在 profile 中存在的 skill 资产。
  - `runSkills`：本次 run 需要注入或要求 agent 使用的 skill。
- MVP 可把 selected skills 的关键内容由 Java / Adapter 编译进 `/v1/runs.instructions`，或在用户消息前追加明确指令。
- 如果要让 agent 自主浏览 skill，启用 `skills` toolset。
- 如果要控制工具能力，用 `platform_toolsets.api_server` 和 `agent.disabled_toolsets`，不是 `skills.disabled`。

### 6. Tools 映射应落到 toolset，不是抽象 bash/filesystem 字段

结论：文档的 tools 字段需要和 Hermes toolset 对齐。置信度：高。

Hermes 暴露工具主要通过 toolsets：

- `terminal`：`terminal`、`process`
- `file`：`read_file`、`write_file`、`patch`、`search_files`
- `code_execution`：`execute_code`
- `web` / `search`
- `browser`
- `vision`
- `image_gen`
- `skills`
- `memory`
- `cronjob`
- `delegation`

API Server 创建 AIAgent 时，会从 `platform_toolsets.api_server` 解析启用 toolsets，默认落到 API Server 平台的工具集合。

影响：

- `bash: true` 不是 Hermes 的稳定配置字段。
- `filesystem: true` 也不是直接配置字段；应映射到 `file` toolset。
- `terminal: false` 但 `bash: true` 语义冲突，因为 bash 能力通常来自 terminal。

建议：

将 AgentSpec 改成更接近 Hermes 的 capability：

```json
{
  "capabilities": {
    "toolsets": ["file", "terminal", "web", "skills"],
    "disabledToolsets": ["browser", "cronjob"]
  }
}
```

或者保留业务抽象，但 Adapter 显式维护映射：

- `shell` -> `terminal`
- `filesystem.read` / `filesystem.write` -> `file`，必要时再通过系统提示限制只读或写入审批
- `codeSandbox` -> `code_execution`
- `webSearch` -> `search` 或 `web`
- `skillLibrary` -> `skills`

注意：Hermes toolset 只控制工具是否暴露，不等于强安全沙箱。真正的租户级安全仍应由部署隔离、工作目录隔离、审批策略和 Adapter 策略共同完成。

### 7. MCP 配置应使用 `mcp_servers`

结论：文档里的 `mcp.json` 表述不准确。置信度：高。

Hermes 原生 MCP 客户端从 profile `config.yaml` 顶层 `mcp_servers` 读取配置。示例形态：

```yaml
mcp_servers:
  gitlab:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-gitlab"]
    env:
      GITLAB_TOKEN: "..."
```

HTTP MCP 则使用 `url`。

影响：

- Adapter 写 `mcp.json` 不会被 Hermes 原生 MCP 自动读取，除非另写桥接逻辑。
- MCP server 增删通常需要重启 agent / gateway 或触发 MCP reload，不能假设热更新对所有运行中 agent 生效。

建议：

- AgentSpec `mcpServers[]` 编译到 profile `config.yaml` 的 `mcp_servers`。
- secrets 解析后写入 `.env` 或本机 secret store，再在 config 中以 `${ENV}` 或 Adapter 渲染后的 env 值表达。不要让 Java 下发明文 token。
- Apply 后重启 profile gateway，或者调用 Hermes 可用的 reload 路径；第一版建议重启，行为更可预测。
- 对 MCP server 做供应链和命令白名单策略，尤其是 `npx -y`、`uvx` 这类运行时下载路径。

### 8. Model 配置字段需要对齐 Hermes

结论：文档里 `model.name -> config.yaml model.default` 基本对，但要补 provider、api_mode、base_url、凭证解析。置信度：中高。

Hermes 的模型解析不只是 `model.default`。它还涉及 provider profile、base_url、api_key、api_mode、fallback、credential pools、provider-specific 配置等。API Server 里的请求 `model` 字段多数情况下是 cosmetic，实际使用服务端配置。

影响：

- Java 传 `model` 给 `/v1/runs` 不一定改变实际模型。
- 如果 Adapter 只写 `model.default`，但 provider 或 key 没配置，run 会失败。
- 多 provider 凭证不应混在同一个 `.env` patch 中无约束写入。

建议：

- AgentSpec 区分：
  - `model.provider`
  - `model.name`
  - `model.baseUrl`（仅自定义 provider）
  - `credentialRef`
  - `reasoning` / `serviceTier` 等可选项
- Adapter 编译时调用或复用 Hermes 配置校验逻辑，至少验证 provider credential 存在。
- Java 不应认为 `/v1/runs.model` 可以覆盖 profile 模型。需要临时覆盖模型时，应确认 Hermes API Server 是否支持 request-level override；当前实现主要是 server-side config。

### 9. Adapter 直接 patch YAML 有风险

结论：可以做，但必须用结构化 YAML patch、文件锁和原子写。置信度：中高。

Hermes config 是 YAML，且部分配置会被 CLI / dashboard / gateway 写入。Adapter 若直接改 YAML，需要避免丢注释、破坏用户配置、并发写冲突和覆盖不相关字段。

影响：

- 全量覆盖 `config.yaml` 会破坏用户已有设置。
- 并发 apply 可能和 Hermes CLI / dashboard 冲突。
- gateway 正在读 config 时写入半截文件会造成启动失败。

建议：

- 使用 YAML parser，做 path-level patch。
- 写前读当前文件并计算 base hash。
- apply 时检查 base hash，变了则重新 plan 或返回 conflict。
- 写入用临时文件 + atomic rename。
- 修改 `.env` 同理只管理 Adapter owning keys，不重排整个文件。

### 10. Gateway 重启不是无成本操作

结论：文档把 restart gateway 放进常规 apply 流程是可行但偏重。置信度：中。

Hermes gateway 有 draining / restart timeout 逻辑，重启可能中断或延迟正在运行的 agent。API Server 也维护进程内 run streams，重启会丢失活跃 run 的 SSE 状态。

影响：

- 每次 apply 都 restart 会影响用户在线对话。
- MCP / toolset / model 变更通常需要 agent 重建或 gateway 重启，但 prompt 变更可以通过 `/v1/runs.instructions` 避免重启。

建议：

- Plan 中把操作分成：
  - `no_restart_required`：metadata、runtime instructions、Java 侧上下文策略。
  - `agent_rebuild_required`：toolsets、MCP、model、reasoning、memory。
  - `gateway_restart_required`：API Server port/key、platform enablement、MCP server set 变更的保守路径。
- MVP 避免频繁写 `SOUL.md` 和重启 gateway；优先 runtime instructions。

## 当前主要卡点

### 卡点 A：AgentSpec 到 Hermes 的精确能力模型还没定义

现有 AgentSpec 把 system prompt、skills、MCP、knowledge、tools、model 放在一起，但只有 system prompt、model、MCP 相对容易映射。skills 和 tools 映射还不准确。

建议先冻结一个 MVP AgentSpec：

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
  "mcpServers": {},
  "metadata": {}
}
```

暂缓复杂 skill enable/disable、知识库 profile 化、细粒度工具权限。

### 卡点 B：多 profile gateway 编排需要端口和生命周期管理

每个 profile 的 API Server 要独立端口、key、pid、health。Adapter 需要内置端口分配和冲突检测。

建议 Adapter 元数据至少记录：

```json
{
  "managedBy": "java-agent-platform",
  "agentId": "agent_10001",
  "appliedVersion": 7,
  "specHash": "sha256:...",
  "profileName": "agent-10001",
  "apiServer": {
    "host": "127.0.0.1",
    "port": 18642,
    "keyRef": "adapter-secret://..."
  },
  "lastAppliedAt": "2026-05-09T19:24:50+08:00"
}
```

### 卡点 C：SSE 断线恢复和事件持久化要由 Java 做

Hermes runs API 是执行接口，不是企业级任务队列。Java 需要自己定义事件模型，并把 Hermes 事件转成业务事件。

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

### 卡点 D：知识库不应第一阶段灌进 Hermes

文档这个判断是对的。知识库通常带 ACL、租户、审计、召回策略。第一阶段由 Java 检索后注入上下文更稳。

建议：

- Java 做 RAG，结果作为 current run context 注入 `instructions` 或 `input`。
- 后续如要让 Hermes 自主检索，再做 Java Knowledge MCP Server。

### 卡点 E：审批和危险工具控制需要设计

Hermes API Server 支持 approval request / approval response，但你们文档没有把审批闭环作为核心设计。

影响：

- terminal/file/code_execution 等工具可能触发审批。
- Java 前端需要展示 approval.request 并回调 `/v1/runs/{run_id}/approval`。
- 如果不处理，run 可能卡在 waiting_for_approval。

建议 MVP 就纳入：

- SSE 收到 `approval.request` 后保存 AgentRun 状态为 `waiting_for_approval`。
- 前端展示 choices：`once`、`session`、`always`、`deny`。
- Java 调 Adapter，Adapter 调 Hermes approval endpoint。

## 对现有文档逐份建议

### `hermes-integration-architecture.md`

保留：

- Java / Adapter / Hermes Gateway 分层。
- 消息流和控制流分离。
- Java 不直接执行 CLI、不直接操作本地目录。
- 配对码绑定模式。

修正：

- 明确 gateway runtime API 是 API Server platform，需要启用 `API_SERVER_ENABLED`。
- Adapter 对 Hermes 不应只写“HTTP 访问 gateway `/v1/*`”，而应写“访问 profile-scoped API Server”。
- `/profiles/{name}/switch` 改为显式 profile scoped 操作，避免 active profile。
- 增加 API Server port/key 管理。

### `hermes-adapter-spec-conversion.md`

保留：

- Java 下发意图，不下发 Hermes YAML patch。
- Adapter 做 Normalize / Plan / Diff / Backup / Apply / Health Check。
- MVP 先用 runtime instructions，再考虑写 profile prompt。
- 知识库第一阶段由 Java 检索。

修正：

- `soul.md` -> `SOUL.md`。
- `mcp.json` -> `config.yaml` 顶层 `mcp_servers`。
- 移除或重写 `skills.disabled` 转换模型。
- Tools 改成 Hermes toolset 映射。
- 明确 request `model` 字段不是 Hermes API Server 的真实模型覆盖机制。
- 增加 approval flow、run stop、run status TTL 限制。

### `hermes-group-chat-orchestration.md`

保留：

- Java 维护 Room / Message / Agent / AgentRun。
- `@agent` 解析和 per-agent 队列。
- profile 只做 runtime，不做业务事实源。
- 不照搬 Web UI 的 Socket.IO AgentClient 进程模型。

修正：

- 不要写“Web UI 当前做法”时过度假设仓库里已有独立群聊 Web UI 代码，除非你们另有外部样本。当前 Hermes dashboard 的主聊天体验是嵌入 `hermes --tui` 的 PTY，不应被当成可复制的 React 群聊实现。
- 群聊上下文不应只塞进 `conversation_history`。可以组合 `instructions` + `conversation_history` + 当前 `input`。
- 增加 approval 和 cancellation 在 room 里的状态设计。

### `hermes-integration-summary.md`

保留：

- 总体架构和落地阶段。
- 风险列表中“不要依赖 active profile”很重要。

修正：

- 文档地图里的 `docs/...` 路径与当前实际目录 `未命名文件夹/...` 不一致。如果这些文档最终移入 `docs/`，再这样写。
- “Hermes Web UI 已实现群聊”的表述需要证据校准。当前仓库主要 dashboard chat 是 PTY 嵌入 TUI；如果群聊实现来自另一分支或外部项目，应注明来源。
- “第一版必须包含 appliedVersion/specHash/profile metadata”可保留，但 metadata 文件要避免被 Hermes profile export/import 误认为 Hermes 原生文件。

### `hermes-technology-choice.md`

保留：

- Java Center + Go Adapter 判断合理。
- Go Adapter 的单二进制、本机探测、HTTP/SSE 转发优势成立。

补充：

- Go Adapter 要做的不只是代理，还要做 profile-scoped process supervisor、port allocator、config patcher、secret renderer、health checker。
- 如果团队没有 Go 运维经验，Adapter API 和升级兼容性会成为真实成本。

## 推荐的 MVP 落地切片

### 第一阶段：只打通 profile + API Server run

目标：用户在 Java 页面 `@agent` 一次，Hermes profile 执行一次，Java 保存最终回复和事件。

范围：

1. Adapter 绑定 Java，心跳上报。
2. Adapter 创建 managed profile。
3. Adapter 为 profile 配置 API Server port/key。
4. Adapter 启动 profile gateway。
5. Java 发起 `POST /adapter/agents/{agentId}/runs`。
6. Adapter 调 Hermes `POST /v1/runs`。
7. Java 订阅或由 Adapter 代订阅 SSE。
8. Java 保存 AgentRun、events、final message。
9. 支持 stop。
10. 支持 approval。

暂缓：

- MCP。
- skill enable/disable。
- Java Knowledge MCP。
- 多 agent 自动互相唤起。
- profile prompt 持久化。
- 复杂回滚。

### 第二阶段：AgentSpec apply

目标：AgentSpec 编译为 profile runtime，支持版本化发布。

实现：

- `POST /agents/plan`
- `POST /agents/apply`
- `GET /agents/{id}/status`
- `POST /agents/{id}/rollback`

第一批可支持字段：

- profileName
- systemPrompt as runtime instructions template
- model provider / name
- API Server port/key
- toolsets
- metadata

第二批再支持：

- `SOUL.md`
- `mcp_servers`
- `.env` secret rendering
- gateway restart / drain
- drift detection

### 第三阶段：群聊编排

目标：Java 成为 room 事实源。

实现：

- Room / RoomAgent / Message / AgentRun。
- `@agent` 解析。
- 同 room 同 agent 串行队列。
- 不同 agent 并发。
- Java 侧 context builder。
- Java WebSocket 推送事件。

## 建议的 Adapter API 调整

现有文档 API 可以保留大体形态，但建议更明确：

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

关键点：

- Java 不直接拿 `profileName` 调 Hermes，尽量通过 `agentId`。
- Adapter 内部维护 `agentId -> profileName -> apiServerUrl/key`。
- 如果必须支持 profile API，也必须显式 profileName，不做 switch。

## 最终判断

当前集成方案不是推倒重来，而是需要“贴实现校准”：

- 架构分层：成立。
- API Server runs 路径：成立，但必须明确启用、认证、profile scoped、非 durable。
- profile runtime：成立，但要使用 `SOUL.md`、profile-scoped gateway、独立端口。
- AgentSpec 转换器：方向成立，但 skills/tools/MCP/model 映射需要重写到 Hermes 实际配置。
- 群聊编排：业务模型成立，但不要复制 Hermes dashboard / Web UI 进程模型；Java 必须做 room 和 run 的事实源。

最危险的误区是把 Hermes 当成一个已经具备企业级多租户任务编排和 durable run store 的服务。它不是。Hermes 当前更像强大的本机 agent runtime。你们的 Java Center 和 Go Adapter 必须补上实例治理、任务持久化、权限、审计、重连恢复和发布编排。

只要守住这个边界，方案可以落地；如果试图让 Java 直接把 Hermes profile、gateway run、local config 当业务事实源，后面会在并发、审计、恢复、权限和多实例迁移上持续出问题。
