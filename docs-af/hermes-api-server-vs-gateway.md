# API Server vs Gateway：Agent 生命周期与消耗对比

Hermes 提供两条接入路径：**API Server**（HTTP API，兼容 OpenAI 格式）和 **Gateway**（长连接平台适配器，如飞书、Telegram、Discord）。两条路径在功能层面都正确——都能接收消息、返回回复——但在 Agent 生命周期管理上完全不同，导致消耗差异可达一个数量级。

本文档面向已经接入 API Server 的上游系统开发者，帮助评估是否要切换到 Gateway 路径。

---

## 问题：同样的"你好"，不同的代价

用 API Server（`POST /v1/responses`）给 Hermes 发两次"你好"：

```
第 1 次: input_tokens=15,594  output_tokens=65   total=15,659
第 2 次: input_tokens=15,624  output_tokens=58   total=15,682
```

两次总计 input ≈ 31,000 tokens。其中约 15,500 tokens 是 system prompt——完全相同。

用 Gateway（飞书）发同样的两次"你好"：

```
第 1 次: input_tokens ≈ 15,600  （首次，全量计费）
第 2 次: input_tokens ≈ 100     （只计增量，system prompt 被 cache 命中）
```

两次总计 input ≈ 15,700 tokens。差异原因在 Agent 生命周期。

---

## 两条路径的 Agent 生命周期

### Gateway：持久复用

Gateway 平台（飞书、Telegram、Discord、Slack、Matrix、WhatsApp、Signal 等）维护一个 **Agent 缓存池**，按 session key 索引。

```
第 1 条消息
  → _agent_cache 未命中 → 创建 AIAgent → _agent_cache[session_key] = agent
  → agent._cached_system_prompt = build_system_prompt(agent)   # 构建一次
  → agent.run_conversation("你好")                              # 首条消息
  → _agent_record_callbacks(agent, ...)                         # 注册下次中断
  → agent 保持存活，等待下一个 turn

第 2 条消息
  → _agent_cache[session_key] 命中 → 复用同一 agent 实例
  → agent._cached_system_prompt 仍然有效 → 不重建
  → agent.run_conversation("你好")                              # 直接跑
  → LLM 端：前 ~15,500 tokens 的 system prompt 命中 prefix cache
```

关键代码在 `gateway/run.py`（`_run_agent` 方法内的 `run_sync` 闭包）：

- 首次创建：`AIAgent(...)` → `_cache[session_key] = (agent, _sig)`
- 后续复用：`cached = _cache.get(session_key); if cached[1] == _sig: agent = cached[0]`
- 每次 turn 前重置计数：`agent._api_call_count = 0`

Agent 会被复用直到：用户发 `/new`、session 过期、或 config 变更导致签名不匹配。Agent 缓存硬上限 128 个实例（`_AGENT_CACHE_MAX_SIZE`），超出时 LRU 淘汰最旧的——对于高并发场景（>128 活跃 session），最不常用的 session 的 agent 会被逐出，下次消息时重建。

### API Server：每次重建

API Server 作为 stateless HTTP 服务，**每次 HTTP 请求都走完整初始化**：

```
POST /v1/responses
  → _run_agent()
    → _create_agent()
      → AIAgent.__init__(...)                     ← 每次 new
        → 解析 runtime config
        → 加载 toolsets 配置
        → 构建 tool schemas（遍历所有注册工具）
        → 加载 context files（AGENTS.md 等）
        → 构建 system prompt（所有层叠加）
    → agent.run_conversation(user_message, conversation_history=history)
    → usage = agent.session_prompt_tokens / completion_tokens
    → return result, usage
  → agent 离开作用域 → GC
```

下一次请求：
```
POST /v1/responses
  → _run_agent()
    → _create_agent()    ← 又是全新的 agent
    → 以上所有初始化再次执行
    → system prompt 重新构建
    → LLM 端：全新的 API 调用，无任何 cache 命中
```

注意 API Server 返回的 `usage` 是**单次请求内**的累计（多轮 tool-call 往返之和），不是跨请求的会话累计。每次请求的 token 计数器从零开始。

---

## 代价拆解

### CPU 开销：Agent 创建

`AIAgent.__init__` 的初始化包括：

1. 设置 60+ 个实例属性（model、provider、base_url、api_key、各类回调、session 引用等）
2. `get_tool_definitions()` —— 遍历所有已注册工具，为每个工具生成 JSON Schema 描述
3. 构建 system prompt（见下一节）
4. 加载 context files（`AGENTS.md`、`CLAUDE.md`，除非 `skip_context_files=True`）
5. 初始化 context compressor、memory manager

对于低频调用（日均 < 50 次），这些开销可以忽略。但在高 QPS 场景下，每请求都走一遍会成为可测量的 CPU 开销。

### Token/费用开销：System Prompt 重建——占大头

这是 **最主要的浪费来源**。Hermes 的 system prompt 通过多层叠加构建（`agent/system_prompt.py`）：

| Layer | 内容 | 是否稳定 |
|-------|------|----------|
| `stable` | 身份声明、行为指南、能力提示词 | 每次相同 |
| `context` | AGENTS.md / CLAUDE.md 等 context files | 每次相同 |
| `volatile` | Memory 提取、用户 profile、时间戳 | 可能变化 |

> **注意**：system prompt 的实际大小因 profile 配置而异。加载的 skills 越多、toolsets 越全、context files 越大，system prompt 越长，cache 命中的收益也越大。下面 "你好" 的数据是 Hermes 默认配置下的实测值。

对于同一 session 的连续消息：
- Gateway：首次构建后 **冻结** 在 `agent._cached_system_prompt`，后续复用 → provider 的 prompt caching 命中 → 后续请求几乎不收费
- API Server：每次从零构建，发给 LLM 的全是 **全新的 API 调用** → prompt caching 永不命中 → **每次都全价**

**量化**（以你的"你好"数据为例）：

| 场景 | 第 1 次 input | 第 2 次 input | 第 3 次 input | 10 次后累计 input |
|------|-------------|-------------|-------------|-----------------|
| API Server | 15,594 | 15,624 | ~15,650 | ~156,000 |
| Gateway（cache 命中） | 15,600 | ~100 | ~100 | ~16,500 |

差额：约 **9.5 倍**。10 轮对话后 Gateway 累计 input 约等于 API Server 的单次。

### 子智能体（Delegation）的放大器效应

当主 Agent 调用 `delegate_task` 孵化子智能体时，每个子智能体也是新建 `AIAgent` 实例。在 API Server 路径下：

- 主 agent：每次请求 new（浪费 1 次）
- 如果主 agent 启动 3 个子智能体：每个 new（浪费 3 次）
- 子智能体如果也是 orchestrator 再 spawn：乘法叠加

在 Gateway 路径下，主 agent 的 system prompt 已被 cache，只有子智能体承担一次性初始化开销。

---

## 功能差异

| 功能 | API Server | Gateway |
|------|-----------|---------|
| Agent 复用 | ❌ 每次 new | ✅ 按 session 缓存复用 |
| Prompt caching | ❌ 永不命中 | ✅ 首条后命中 |
| 消息队列 | ❌ 无 | ✅ per-chat 串行锁 |
| 中断支持 | ❌ 无法中断正在跑的 Agent | ✅ 新消息可中断 |
| `/new` `/stop` | ❌ 不支持 | ✅ 支持 |
| 会话持久化 | SessionDB（SQLite） | SessionDB + 内存 agent |
| Typing indicator | ❌ | ✅ |
| 媒体批处理 | ❌ | ✅ 飞书等平台支持 |
| 接入方式 | HTTP REST / SSE | WebSocket 长连接 / Webhook |
| 生态兼容 | OpenAI SDK 直接调用 | 需要 Hermes 适配器 |

---

## 决策指南

### 继续用 API Server 的场景

- **低频调用**：日均 < 50 次，手工触发或后台定时任务。Agent 重建的绝对开销可忽略。
- **需要 OpenAI-compatible API**：你的上游系统已经集成了 OpenAI SDK、Open WebUI、Continue 等生态工具，换协议成本高。
- **短对话**：每次对话只有 1-2 轮就结束。Prompt caching 的收益无法兑现。
- **不需要会话管理**：不需要 `/new`、`/stop`、中断、消息队列。

在这些场景下，API Server 的额外开销绝对值不大，切换到 Gateway 的工程成本不划算。

### 切换到 Gateway 路径的场景

- **高 QPS 或长 system prompt**：你的 system prompt 如果 15,000+ tokens，每次全价计费的浪费会随时间累积放大。Gateway 下只有首次全价。
- **频繁使用 delegation**：主 Agent 如果经常启动子智能体，API Server 的放大器效应会让浪费倍增。
- **需要中断和会话管理**：用户发新消息时需要打断当前 Agent 运行（而不是排队等）。
- **你的上游系统是内部服务**：不依赖 OpenAI SDK 生态，愿意适配 Hermes 自身的协议。

### 可行的切换路径

如果你的上游是内部服务，有三条路可走。

#### 路径 1：对接现有的 Gateway 平台适配器

如果你的团队已有飞书、Telegram 等平台在使用，可以考虑让你的上游系统通过其中某个平台的消息通道发消息，间接走 Gateway 路径。代价是消息格式要适配平台协议。

#### 路径 2：新增自定义 Platform Adapter（推荐）

参考 `gateway/platforms/feishu.py` 的结构（`FeishuAdapter extends BasePlatformAdapter`），实现自己的平台适配器，接入 Gateway Runner。这让你的上游系统享受 Agent 缓存复用的全部收益，同时保持消息格式自由。

核心工作量：
- 实现 `connect()` / `disconnect()` / `send()` / `keep_typing()` 等接口
- 处理消息接收和事件分发
- Gateway Runner 本身无需修改——适配器通过插件机制发现

**注意**：此路径需要少量核心改动来支持 Session ID 透传和 MCP `user_id_type` 透传。详细见下一节。

#### 路径 3：给 API Server 加 Agent 池（不推荐）

在 api_server 内部增加 session-level 的 Agent 缓存池，按 `session_id` 索引复用，配合 HTTP 长连接或会话关联头。这是工作量最大的选项，需要对 api_server 做结构性改造。

---

## 自定义 Gateway Adapter 实现指南

如果选择路径 2，本节详细描述如何实现自定义 Gateway adapter，以及如何将已在 api_server 中实现的功能（Session ID 透传、MCP `user_id_type` 透传）迁移到 Gateway 路径。

### 架构概览

自定义 adapter 在 Gateway 架构中的位置：

```
你的上游系统
  │
  │  (你的协议：HTTP / WebSocket / gRPC / ...)
  │
  ▼
YourUpstreamAdapter  (extends BasePlatformAdapter)
  │  connect()          — 建立与上游的连接
  │  disconnect()       — 断开连接
  │  send(chat_id, msg) — 向指定会话发送消息
  │  handle_message()   — 接收消息 → 转为 MessageEvent
  │
  ▼
GatewayRunner  (gateway/run.py — 不改动)
  │  _handle_message_with_agent()
  │    → SessionStore.get_or_create_session(source)
  │    → _agent_cache 查找/创建 AIAgent
  │    → agent.run_conversation(message)
  │    → 通过 adapter.send() 发回结果
```

Adapter 的核心职责：
1. **协议转换**：把你的上游系统的消息格式转为 `MessageEvent`
2. **会话路由**：构建 `SessionSource`，让 Gateway 的 SessionStore 正确路由到同一个 session
3. **消息收发**：实现 `send()` 把 Agent 回复发回上游

Adapter **不需要**管理 Agent 生命周期——GatewayRunner 的 `_agent_cache` 自动处理 Agent 创建、缓存、复用和淘汰。

### 已改动功能的迁移

以下两个功能之前实现在 api_server 中。切换到 Gateway adapter 后，核心链路（`AIAgent` → `model_tools` → MCP）的改动已经存在，只需补齐 Gateway 侧的入口。

#### 功能 1：Session ID 透传

**api_server 中的实现**：读取 `X-Hermes-Session-Id` HTTP header，直接作为 `session_id` 传给 `AIAgent`。

**Gateway 中的差异**：Gateway 的 `session_id` 由 `SessionStore.get_or_create_session()` 自动生成（格式 `20260610_120000_abc12345`），adapter 无法直接指定。

**需要的核心改动**（1 个文件，~5 行）：

`gateway/session.py` — `SessionStore.get_or_create_session` 接受可选的 `external_session_id` 参数：

```python
# 改动前
session_id = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"

# 改动后
session_id = external_session_id or f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
```

同时 `SessionSource` 加一个可选字段 `external_session_id: Optional[str] = None`。`GatewayRunner._handle_message_with_agent` 调用 `get_or_create_session` 时改为传入 `source.external_session_id`。

**Adapter 侧的使用**：

```python
# adapter 中，从上游传入的 Session-Id header 取值
source = SessionSource(
    platform=Platform.CUSTOM,
    chat_id=incoming_msg["chat_id"],
    user_id=incoming_msg["user_id"],
    external_session_id=incoming_msg.get("session_id"),  # ← 透传
)
```

GatewayRunner 的 `get_or_create_session(source)` 自动使用这个 ID。首次调用时创建该 session；后续调用时复用。

#### 功能 2：MCP `user_id_type` 透传

**api_server 中的实现**：读取 `X-Hermes-User-Id-Type` header → `_create_agent` → `AIAgent._user_id_type` → `model_tools.handle_function_call` → `**kwargs` → MCP `meta`。

**此功能的完整传播链**：

```
                api_server 路径              │        Gateway adapter 路径
                                            │
HTTP header ─→ api_server.py ─→ ... ─┐     │   adapter parse ─→ SessionSource.user_id_type
(读取 header)    (透传参数)    │     │     │   (适配器解析)       (新字段)
                               ▼     │     │
                         AIAgent._user_id_type  ←── gateway/run.py (需改 1 行)
                               │     │
                               ▼     │
                    model_tools.py      │     │   ← 以下全部复用已有改动
                    handle_function_call│     │
                               │        │
                               ▼        │
                    mcp_tool.py  ───────┘
                    meta["user_id_type"]
```

**需要的核心改动**（2 处，~5 行）：

1. `gateway/session.py` — `SessionSource` 加字段：`user_id_type: Optional[str] = None`
2. `gateway/run.py` — AIAgent 构造时传入：`user_id_type=source.user_id_type`

其余文件（`run_agent.py`、`agent/agent_init.py`、`agent/tool_executor.py`、`model_tools.py`、`tools/mcp_tool.py`）**不需要额外改动**——你的 commit `c6660ca6b` 已经在这些文件中打通了链路的后续半段。Gateway 侧只需把入口接上。

**Adapter 侧的使用**：

```python
# adapter 中，从上游传入的 User-Id-Type header 取值
source = SessionSource(
    platform=Platform.CUSTOM,
    chat_id=incoming_msg["chat_id"],
    user_id=incoming_msg["user_id"],
    user_id_type=incoming_msg.get("user_id_type"),  # ← 透传
)
```

GatewayRunner 在创建 AIAgent 时自动将此值传入，后续自动传播到 MCP 工具调用的 `meta` 中。

### 核心改动总清单

| 文件 | 改什么 | 行数 | 必要性 |
|------|--------|------|--------|
| `gateway/session.py` | `SessionSource` 加 `external_session_id` 和 `user_id_type` 字段 | ~4 行 | 两个功能都需要 |
| `gateway/session.py` | `SessionStore.get_or_create_session` 接受可选 `external_session_id` | ~3 行 | Session ID 透传 |
| `gateway/run.py` | `_handle_message_with_agent` 中传 `external_session_id` 给 SessionStore | ~2 行 | Session ID 透传 |
| `gateway/run.py` | AIAgent 构造时传 `user_id_type=source.user_id_type` | ~1 行 | MCP user_id_type 透传 |
| **合计** | | **~10 行** | |

以上改动全部在 `gateway/` 目录内。`run_agent.py`、`agent/`、`tools/` 无需任何新改动——你的已有 commit 可以直接复用。

### Adapter 实现要点

自定义 adapter 需要实现的核心方法：

```python
from gateway.platforms.base import BasePlatformAdapter, MessageEvent, MessageType
from gateway.session import SessionSource, Platform

class YourUpstreamAdapter(BasePlatformAdapter):
    """连接你的上游系统的 Gateway 适配器。"""

    async def connect(self) -> None:
        """建立与上游系统的长连接（WebSocket / 长轮询 / ...）。"""
        ...

    async def disconnect(self) -> None:
        """断开连接，清理资源。"""
        ...

    async def send(self, chat_id: str, content: str, **kwargs) -> SendResult:
        """向指定会话发送消息。GatewayRunner 调用此方法投递 Agent 回复。"""
        ...

    async def keep_typing(self, chat_id: str, stop_event: asyncio.Event = None, **kwargs):
        """（可选）显示"正在输入"状态，直到 stop_event 被 set。"""
        ...

    # ── 消息接收 ──
    # 当收到上游消息时，转为 MessageEvent 并调用：
    #   await self.handle_message(event)
    # GatewayRunner 自动接管后续流程。
```

关键点：
- `SessionSource` 的 `chat_id` 和 `user_id` 决定 `session_key`，务必保持稳定——同一个用户在同一会话中的这两项不应变化，否则会被路由到不同的 session
- `external_session_id` 和 `user_id_type` 是可选字段，只有在需要透传时才设置
- `handle_message(event)` 是异步的，返回后 Agent 就已经开始处理了。如需获取最终回复，可以通过回调或轮询 adapter 内部的 pending reply 队列
- 不要在 adapter 中缓存或复用 `AIAgent` 实例——GatewayRunner 的 `_agent_cache` 已经做了这件事
