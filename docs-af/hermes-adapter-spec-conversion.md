# Hermes Adapter AgentSpec 转换方案

## 背景

Java 层负责 Agent 的业务定义，包括角色、系统提示词、技能、MCP 服务、知识库和工具能力。Hermes 层负责实际执行。中间需要一个 Go Adapter 将 Java 的 AgentSpec 转换成 Hermes 可运行的 profile、配置和 run 参数。

核心原则：

```text
Java 管 AgentSpec
Adapter 管转换和落地
Hermes 管执行
```

Adapter 不应只是一个简单转发器，而应是 AgentSpec 到 Hermes Runtime 的编译器和执行器。

## 设计目标

- Java 不感知 Hermes 本地文件结构
- Hermes profile 不作为业务事实源
- Adapter 负责所有 Hermes 本地转换
- 转换过程可预览、可审计、可回滚
- 支持多 profile、多实例和版本对账
- 支持后续扩展 MCP、知识库和工具能力

## 核心模型

### AgentSpec

AgentSpec 是 Java 下发给 Adapter 的业务定义。

示例：

```json
{
  "agentId": "agent_10001",
  "version": 7,
  "displayName": "后端开发助手",
  "profileName": "agent_10001",
  "systemPrompt": "你是一个资深 Java 后端开发 Agent...",
  "model": {
    "provider": "openai",
    "name": "gpt-4.1"
  },
  "skills": {
    "enabled": ["api-design", "code-review", "debug-like-expert"]
  },
  "mcpServers": [
    {
      "name": "gitlab",
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@xxx/gitlab-mcp"],
      "envRefs": {
        "GITLAB_TOKEN": "secret://gitlab-token"
      }
    }
  ],
  "knowledge": [
    {
      "kbId": "kb_java_backend",
      "mode": "java_retrieval"
    }
  ],
  "tools": {
    "bash": true,
    "terminal": false,
    "filesystem": true,
    "skillTools": true
  }
}
```

Java 下发的是意图，不是 Hermes 的 `config.yaml` patch。

### NormalizedAgentSpec

Adapter 收到 AgentSpec 后，先转换为内部规范化格式。

规范化动作：

- 校验 `agentId`
- 校验 `version`
- 校验 `profileName`
- 校验 model 是否可用
- 校验 skill 是否存在或可安装
- 校验 tools 是否能映射到 Hermes
- 解析 secret 引用
- 生成 spec hash
- 生成 Adapter 内部稳定结构

### HermesProfilePlan

HermesProfilePlan 是 Adapter 编译后的执行计划。

示例：

```json
{
  "profileName": "agent_10001",
  "operations": [
    {
      "type": "ensure_profile",
      "profileName": "agent_10001"
    },
    {
      "type": "write_file",
      "path": "soul.md",
      "contentHash": "sha256:..."
    },
    {
      "type": "patch_yaml",
      "path": "config.yaml",
      "paths": ["model.default", "skills.disabled"]
    },
    {
      "type": "write_env",
      "path": ".env",
      "keys": ["GITLAB_TOKEN"]
    },
    {
      "type": "write_file",
      "path": "mcp.json",
      "contentHash": "sha256:..."
    },
    {
      "type": "restart_gateway"
    },
    {
      "type": "health_check"
    }
  ]
}
```

Plan 的价值：

- 支持 dry-run
- 支持 diff
- 支持审计
- 支持回滚
- 支持失败定位
- 支持幂等 apply

## 转换流水线

完整流水线：

```text
AgentSpec
  -> Normalize
  -> Read HermesProfileState
  -> Compile HermesProfilePlan
  -> Diff
  -> Backup
  -> Apply
  -> Restart / Reload Gateway
  -> Health Check
  -> Record Applied Metadata
```

### 1. Normalize

Adapter 不应直接拿 Java 的原始 JSON 写 Hermes 文件。第一步必须规范化。

输出内容包括：

- `agentId`
- `profileName`
- `version`
- `specHash`
- `enabledSkills`
- `disabledSkills`
- `configPatch`
- `envPatch`
- `filePatch`
- `restartRequired`

### 2. Read HermesProfileState

Adapter 显式读取指定 profile 的当前状态，不依赖当前 active profile。

需要读取：

- profile 是否存在
- `config.yaml`
- `.env`
- system prompt 文件
- skills 目录
- MCP 配置
- gateway 状态
- `.agent-platform.json`

### 3. Compile HermesProfilePlan

Adapter 将 NormalizedAgentSpec 和 HermesProfileState 编译成 HermesProfilePlan。

这一步只生成计划，不写文件。

### 4. Diff

比较当前状态和目标状态，生成变更摘要。

示例：

```json
{
  "changes": [
    "create_profile",
    "update_system_prompt",
    "update_skills_disabled",
    "update_mcp_config",
    "restart_gateway"
  ]
}
```

### 5. Backup

对所有将被修改的文件做备份：

- `config.yaml`
- `.env`
- `soul.md`
- MCP 配置文件
- Adapter metadata

### 6. Apply

按固定顺序执行：

1. ensure profile
2. write prompt
3. patch config
4. write env
5. write MCP config
6. write metadata
7. restart gateway
8. health check

### 7. Rollback

如果 apply 失败或 health check 失败：

1. 停止或重启失败的 gateway
2. 恢复备份文件
3. 尝试恢复 gateway
4. 返回 apply failed
5. Java 将该版本标记为发布失败

## 字段转换策略

### System Prompt

推荐分两阶段处理。

第一阶段：

```text
AgentSpec.systemPrompt -> /v1/runs instructions
```

优点：

- 不依赖 Hermes 本地 prompt 文件结构
- 每次 run 都能绑定 AgentSpec version
- 回滚和灰度更简单

第二阶段：

```text
AgentSpec.systemPrompt -> profile/soul.md
```

优点：

- profile 更完整
- agent 运行时身份更稳定

建议：

- MVP 先使用 run-time instructions
- 稳定后再持久化到 profile prompt 文件
- 即使写入 profile，run 时仍可带上版本化 instructions

### Skills

Java 应表达启用哪些 skill：

```json
{
  "skills": {
    "enabled": ["api-design", "code-review"]
  }
}
```

Hermes 侧通常更接近 disabled list：

```yaml
skills:
  disabled:
    - frontend-design
    - write-docs
```

Adapter 转换逻辑：

```text
installedSkills - enabledSkills = disabledSkills
```

流程：

1. 扫描 profile 的 skills 目录
2. 校验 enabledSkills 是否已安装
3. 缺失时执行安装或返回错误
4. 计算 disabledSkills
5. patch `config.yaml`

Java 不下发 `skills.disabled`，只下发业务意图。

### MCP 服务

MCP 服务应以结构化方式定义。

Java：

```json
{
  "name": "gitlab",
  "transport": "stdio",
  "command": "npx",
  "args": ["-y", "@modelcontextprotocol/server-gitlab"],
  "envRefs": {
    "GITLAB_TOKEN": "secret://agent_10001/gitlab-token"
  }
}
```

Adapter 转换：

```text
MCP definition
  -> secret resolution
  -> .env patch
  -> Hermes MCP config file or config section
  -> gateway restart / reload
```

要求：

- Java 不传明文 token
- Adapter 负责将 secret 写入本机 `.env` 或本机 secret store
- `config.yaml` 中只放引用或非敏感配置
- Hermes MCP schema 变化时只改 Adapter renderer

### 知识库

第一阶段不建议直接灌入 Hermes profile。

推荐模式：

```text
AgentSpec.knowledge
  -> Java 根据用户权限检索知识库
  -> Java 将检索结果注入 run context
  -> Hermes 负责推理
```

原因：

- 知识库通常强依赖用户权限
- Java 更适合做 ACL、审计和检索策略
- 避免 Adapter 持有过多业务数据权限

第二阶段可以将知识库封装为 MCP tool：

```text
Knowledge Base
  -> Java Knowledge MCP Server
  -> Adapter 写 MCP 配置
  -> Hermes agent 调用工具
```

### Tools

Java 定义抽象能力：

```json
{
  "tools": {
    "bash": true,
    "terminal": false,
    "filesystem": true,
    "skillTools": true
  }
}
```

Adapter 维护 capability mapping：

```text
bash -> Hermes bash capability
terminal -> Hermes terminal capability
filesystem -> Hermes filesystem capability
skillTools -> Hermes skill tools capability
```

实际 Hermes config path 由 Adapter 管理。Java 不依赖 Hermes 的字段名。

### Model

Java：

```json
{
  "model": {
    "provider": "openai",
    "name": "gpt-4.1"
  }
}
```

Adapter 转换：

```text
model.name -> config.yaml model.default
provider credentials -> .env or auth.json
```

模型选择和凭证应分开：

- 模型选择属于 AgentSpec
- 凭证应通过 secret 引用交给 Adapter

## Profile 生命周期

推荐映射：

```text
一个 Java Agent -> 一个 Hermes Profile
```

但不要反向假设：

```text
一个 Hermes Profile -> 一个 Java Agent
```

Hermes 中可能存在手工 profile、默认 profile、调试 profile。Adapter 只管理带 metadata 的 profile。

Adapter 应在 profile 目录写入：

```json
{
  "managedBy": "java-agent-platform",
  "agentId": "agent_10001",
  "profileName": "agent_10001",
  "appliedVersion": 7,
  "specHash": "sha256:...",
  "appliedAt": "2026-05-09T00:00:00Z"
}
```

建议文件名：

```text
.agent-platform.json
```

## Adapter API

### Plan

生成执行计划，不落地。

```http
POST /agents/plan
```

返回：

```json
{
  "agentId": "agent_10001",
  "version": 7,
  "profileName": "agent_10001",
  "changes": [
    {
      "type": "update_file",
      "target": "soul.md"
    },
    {
      "type": "patch_yaml",
      "target": "config.yaml",
      "paths": ["skills.disabled", "model.default"]
    },
    {
      "type": "restart_gateway"
    }
  ],
  "warnings": []
}
```

### Apply

执行转换和落地。

```http
POST /agents/apply
```

返回：

```json
{
  "success": true,
  "agentId": "agent_10001",
  "profileName": "agent_10001",
  "appliedVersion": 7,
  "specHash": "sha256:...",
  "gateway": {
    "url": "http://127.0.0.1:8642",
    "healthy": true
  }
}
```

### Status

查询应用状态。

```http
GET /agents/{agentId}/status
```

返回：

```json
{
  "agentId": "agent_10001",
  "profileName": "agent_10001",
  "desiredVersion": 7,
  "appliedVersion": 7,
  "status": "synced",
  "lastAppliedAt": "2026-05-09T00:00:00Z"
}
```

### Rollback

回滚到上一成功版本。

```http
POST /agents/{agentId}/rollback
```

## Adapter 内部模块建议

```text
internal/spec
  AgentSpec structs
  validation

internal/compiler
  Normalize
  CompileToPlan

internal/hermes
  ProfileManager
  ConfigYaml
  EnvFile
  SkillScanner
  GatewayManager
  CliRunner

internal/apply
  Planner
  Differ
  BackupManager
  Applier
  RollbackManager

internal/server
  HTTP handlers
```

核心接口：

```go
type Compiler interface {
    Compile(spec AgentSpec, state HermesProfileState) (HermesProfilePlan, error)
}

type Applier interface {
    Apply(plan HermesProfilePlan) (ApplyResult, error)
}

type StateReader interface {
    ReadProfile(profileName string) (HermesProfileState, error)
}
```

## 并发控制

同一个 profile 同一时间只能有一个 apply。

建议：

- Adapter 内存锁
- profile 目录文件锁
- apply 请求带 idempotency key
- 重复 apply 同一 specHash 时直接返回已同步

锁粒度：

```text
profileName
```

## 最小可行闭环

第一版建议只做：

1. 创建 Hermes profile
2. 写 `.agent-platform.json`
3. run 时注入 systemPrompt 到 instructions
4. 扫描 skills
5. 计算并写入 `skills.disabled`
6. patch `config.yaml`
7. 重启 gateway
8. health check
9. 记录 appliedVersion

暂缓：

- MCP 服务完整挂载
- 知识库作为 tool 挂载
- 复杂 tool capability
- profile prompt 文件持久化
- 自动安装 skill

## 主要风险

### Java 下发 Hermes config patch

风险：

- Java 与 Hermes 内部结构耦合
- Hermes schema 变化会影响 Java

规避：

- Java 只下发 AgentSpec
- Adapter 负责转换

### 直接覆盖 config.yaml

风险：

- 覆盖 api_server、provider、platform 等已有配置

规避：

- 只做局部 patch
- 写前备份
- 写后 parse 校验

### 依赖 active profile

风险：

- 多 profile 场景下写错目标

规避：

- 所有操作显式指定 profileName
- Adapter 不依赖当前 active profile

### 没有版本和 hash

风险：

- 无法判断 Java 定义和 Hermes 状态是否一致

规避：

- AgentSpec 必须带 version
- Adapter 记录 specHash 和 appliedVersion

### 没有 dry-run

风险：

- 发布前不知道会改什么

规避：

- 提供 `/agents/plan`

## 最终建议

Adapter 的转换逻辑应定义为：

```text
AgentSpec
  -> NormalizedAgentSpec
  -> HermesProfilePlan
  -> File / CLI / Gateway Operations
```

字段转换策略：

```text
systemPrompt -> run.instructions first, soul.md later
skills -> config.yaml skills.disabled
mcpServers -> Hermes MCP config + .env
knowledge -> Java retrieval context first, MCP tool later
tools -> capability mapping -> Hermes config
model -> config.yaml model.default + env/auth references
profile -> hermes profile create/use inside Adapter
```

这能保证：

- Java 是事实源
- Adapter 是转换器
- Hermes 是运行时
- profile 可重建
- 配置可版本化
- apply 可回滚
- drift 可检测

