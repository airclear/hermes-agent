# Hermes MCP 异步长任务支持方案

## 1. 问题场景

Agent 调用 MCP 工具触发远端异步任务（执行时长 30 分钟到 3 小时）。MCP 调用本身 1 秒内返回一个 `task_id`，远端任务在后台执行。Agent 需要等待远端任务完成后拿到结果，才能继续 workflow 的下一步。

**当前限制：**

- MCP tool handler 不理解"异步任务"语义——它调用一个 tool，拿到返回值就结束
- `_run_on_mcp_loop` 在阻塞等待期间不调用 activity callback，30 分钟后网关闲时超时会杀死 agent
- delegate_task 子 agent 的心跳检测只看 `api_call_count` 和 `current_tool` 是否变化，长时间不变的 MCP 调用会被误判为卡死

## 2. 方案对比总览

### 2.1 机制对比

| 维度 | 方案一：Server 端阻塞 | 方案二：Handler 端轮询 | 方案三：SSE Push 等待 |
|------|----------------------|----------------------|----------------------|
| 谁改代码 | MCP server | Hermes handler | Hermes handler + mcp_tool.py 扩展点 |
| Agent 感知 | 无感知，一次慢调用 | 无感知，一次慢调用 | 无感知，一次慢调用 |
| server 接口要求 | 启动接口阻塞 | 启动 + 状态查询两个接口 | 启动接口立即返回 + SSE notification |
| `call_tool` 次数 | 1 次 | N 次（每次 poll） | 1 次 |
| 进度可见性 | 无（黑盒等待） | 每次 poll 可见 | 实时推送 |
| 超时控制 | server 的 `timeout` | `poll_interval` + 总 `timeout` | 总 `timeout` |
| 失败处理 | server 内部感知并返回 | handler 解析 status 返回的错误 | server push 失败 notification |
| server 实现模式 | tool handler 内循环 poll + sleep | 提供 start + status 两个 tool | tool 返回 task_id，后续 SSE push |
| 适用条件 | 你能控制 MCP server | server 暴露了 status tool | server 支持 SSE transport + 自定义 notification | 允许人工介入确认 |

**方案五（Webhook 回调，第 10 节）不在此表中——它不需要 Hermes 侧任何代码改动，也不需要 Agent 等待。它利用已有的 API Server `/api/sessions/{id}/chat` 端点，让 MCP server 完成后回调 Hermes。**

### 2.2 部署方式对比

方案一至三可以通过「直接修改核心代码」或「插件化部署」实现。方案四**不需要任何代码改动**——它是一个纯 workflow 设计层面的方案：

| 维度 | 直接修改 | 插件化部署（第 7 节） |
|------|---------|---------------------|
| 方案一/二 改动文件 | `mcp_tool.py`、`delegate_tool.py` | 仅 `delegate_tool.py` + 新建插件 |
| 方案三 改动文件 | `mcp_tool.py`、`delegate_tool.py` | `mcp_tool.py` 扩展点 + `delegate_tool.py` + 新建插件 |
| 工具命名 | 不改名 | `async_` 前缀，与原始 tool 并存 |
| Per-profile 隔离 | 全局生效 | 按 profile 的 toolset 配置控制 |
| 升级兼容性 | 与 Hermes 主分支合并冲突风险 | 独立文件，升级不影响 |
| 部署复杂度 | 低（直接改代码） | 中（需配置 plugin + profile + toolset） |
| 限制 | 无 | 无（同进程可共存） |

两种部署方式都需要 Hermes 侧的**共同基础设施改动**（见第 6 节）。插件方式也需要实施第 6.2 节的心跳修复。

### 2.3 核心文件改动汇总

三种方案对 Hermes 核心文件的改动量对比：

| 改动位置 | 方案一 | 方案二 | 方案三 |
|---------|--------|--------|--------|
| `mcp_tool.py` — `_run_on_mcp_loop` activity touch | ✅ ~10 行 | ✅ ~10 行 | ✅ ~10 行 |
| `mcp_tool.py` — `_make_tool_handler` 签名/分支 | | ✅ ~40 行 | |
| `mcp_tool.py` — `_discover_tools` 注册传参 | | ✅ ~5 行 | |
| `mcp_tool.py` — `MCPServerTask` notification hook | | | ✅ ~12 行 |
| `delegate_tool.py` — 心跳 `seconds_since_activity` | ✅ ~10 行 | ✅ ~10 行 | ✅ ~10 行 |
| **mcp_tool.py 总计** | **~10 行** | **~55 行** | **~22 行** |
| **总计** | **~20 行** | **~65 行** | **~32 行** |

三种方案都需要第 6.1 节的 activity touch 和第 6.2 节的心跳修复。方案二多改了 handler 构造逻辑（函数签名穿透到注册处，上游 merge 冲突风险最高）。方案三多了一个 notification hook 扩展点——不改变现有 handler 逻辑，只在 `case _` 分支中 dispatch，冲突风险低。

**插件方式（第 7 节）不涉及上述任何 `mcp_tool.py` 改动**（方案三的 notification hook 除外），它通过注册 `async_` 前缀的新 tool 提供异步能力，与原始 MCP tool 并行存在。

**方案四（第 9 节）改动量为零**——不修改任何 Hermes 核心文件，通过 workflow 设计规避技术约束。

**方案五（第 10 节）改动量为零**——利用已有的 API Server endpoint，让 MCP server 完成后回调 Hermes。

## 3. 方案一：MCP Server 端阻塞

### 原理

MCP server 收到 `call_tool("batch_start", params)` 后不立即返回，而是在服务端内部轮询远端任务状态，直到任务完成后一次性返回最终结果给 Agent。

```
Agent                  MCP Server              远端系统
  │                        │                       │
  ├── call_tool("batch_execute", {params}) ──────→│
  │                        │                       │
  │                        │── 启动任务 ──────────→│
  │                        │   ← {task_id}          │
  │                        │                       │
  │                        │   sleep 60s            │
  │                        │── 查询状态(task_id) ──→│
  │                        │   ← {status:"running"} │
  │                        │   ... (重复轮询)        │
  │                        │── 查询状态(task_id) ──→│
  │                        │   ← {status:"done", result:...} │
  │                        │                       │
  │   ← {result: ...}      │                       │
  │                        │                       │
```

Agent 看到的只是一次耗时长但最终成功的工具调用。

### MCP Server 改造

Server 的 tool 实现从"启动即返回"改为"启动 + 内部轮询 + 完成后返回"：

```python
# 改前
async def handle_batch_execute(params):
    task_id = await remote.start_task(params)
    return {"task_id": task_id, "status": "queued"}

# 改后
async def handle_batch_execute(params):
    task_id = await remote.start_task(params)
    while True:
        await asyncio.sleep(60)
        status = await remote.get_status(task_id)
        if status["status"] == "done":
            return {"task_id": task_id, "status": "done", "result": status["result"]}
        if status["status"] == "failed":
            return {"task_id": task_id, "status": "failed", "error": status["error"]}
```

### Hermes 侧改造

**必须：** 调大 server 的 `timeout` 配置到至少等于远端任务的最长执行时间。否则 `_run_on_mcp_loop` 会在超时后抛 `TimeoutError`，此时 MCP server 端可能还在轮询。

```yaml
# ~/.hermes/config.yaml
mcp_servers:
  my-batch-server:
    url: "https://batch.example.com/mcp"
    timeout: 10800   # 3 小时，必须 ≥ 远端任务最长耗时
```

除此以外，**第 6 节的共同基础设施改动也必须实施**——`_run_on_mcp_loop` 的 activity touch 和 delegate_task 的心跳修复是两种方案的共同前提。

MCP 传输层 keepalive：Streamable HTTP 传输自带 SSE keepalive 机制（`mcp_tool.py` 中的 `_KEEPALIVE_INTERVAL`），不需要额外改动。如果使用 stdio 传输则无此问题。

## 4. 方案二：Hermes Handler 端轮询

### 原理

MCP server 提供两个 tool：`batch_start`（启动）和 `batch_status`（查询）。Hermes handler 在调用 `batch_start` 拿到 `task_id` 后自动轮询 `batch_status`，直到完成，然后将最终结果返回给 Agent。

Agent 看到的仍然只是一次工具调用——轮询逻辑对 Agent 完全透明。

### MCP Server 接口约定

需要两个 MCP tool：

```
batch_start(params)     → {"task_id": "...", "status": "queued"}
batch_status(task_id)   → {"status": "running"} 或 {"status": "done", "result": ...}
```

server 端不需要改——这就是它当前已经暴露的接口。

### Hermes 侧改造

#### 4.1 配置模型

在 `config.yaml` 的 `mcp_servers` 中新增 `async_tools` 块，描述启动 tool 和状态 tool 的关系：

```yaml
mcp_servers:
  my-batch-server:
    url: "https://batch.example.com/mcp"
    timeout: 10800
    async_tools:
      batch_start:                          # 启动 tool 名称
        polls: "batch_status"               # 用哪个 tool 轮询
        task_id_path: "task_id"             # 从 start 返回的 JSON 中取 task_id 的 key
        task_id_param: "task_id"            # 传给 status tool 的参数名
        done_field: "status"                # 判断完成的字段
        done_value: "done"                  # 完成的字段值
        poll_interval: 60                   # 轮询间隔（秒）
```

#### 4.2 `_make_tool_handler` 和 handler 注册路径改造

改动涉及两个位置：

**位置一：`_make_tool_handler` 函数签名和实现（`mcp_tool.py`）**

当前 `_make_tool_handler(server_name, tool_name, tool_timeout)` 内部只有一个 `_handler`，里面构造 `_call` lambda 做单次 `call_tool`。改造后增加 `async_config` 参数，当配置存在时走轮询路径：

```python
def _make_tool_handler(server_name, tool_name, tool_timeout, async_config=None):
    def _handler(args, **kwargs):
        # ... circuit breaker / server lookup 等现有逻辑不变 ...

        if async_config is None:
            # 普通模式（当前行为）：单次 call_tool
            async def _call():
                async with server._rpc_lock:
                    result = await server.session.call_tool(tool_name, arguments=args)
                # ... 现有的 result 解析逻辑 ...
                return json.dumps({"result": text_result})
        else:
            # 异步模式（新增）：启动 + 轮询
            async def _call():
                # 1. 调启动 tool
                async with server._rpc_lock:
                    start_result = await server.session.call_tool(tool_name, arguments=args)
                start_data = json.loads(start_result.content[0].text)
                task_id = _resolve_path(start_data, async_config["task_id_path"])

                # 2. 轮询状态
                while True:
                    await asyncio.sleep(async_config.get("poll_interval", 60))
                    async with server._rpc_lock:
                        status_args = {async_config.get("task_id_param", "task_id"): task_id}
                        status_result = await server.session.call_tool(
                            async_config["polls"], arguments=status_args
                        )
                    status_data = json.loads(status_result.content[0].text)
                    done_value = _resolve_path(status_data, async_config["done_field"])
                    if done_value == async_config["done_value"]:
                        return json.dumps({"task_id": task_id, "result": status_data})

        return _run_on_mcp_loop(_call, timeout=tool_timeout)
    return _handler
```

**位置二：handler 注册处传入 `async_config`（`mcp_tool.py` 中 `_discover_tools` 方法）**

当前注册 handler 的调用为：

```python
handler = _make_tool_handler(server_name, tool.name, self.tool_timeout)
```

改为从 server config 读取 `async_tools` 并匹配当前 tool：

```python
async_config = None
async_tools_cfg = self._config.get("async_tools", {})
if tool.name in async_tools_cfg:
    async_config = async_tools_cfg[tool.name]
handler = _make_tool_handler(server_name, tool.name, self.tool_timeout, async_config)
```

#### 4.3 粒度选项

`async_tools` 的配置粒度可以按需简化。最小可行版本只需要三个必填字段：

```yaml
async_tools:
  batch_start:
    polls: "batch_status"
    task_id_path: "task_id"
    done_field: "status"
    done_value: "done"
    # 以下有默认值：
    # task_id_param: "task_id"
    # poll_interval: 60
```

`task_id_path` 和 `done_field` 支持嵌套 key（如 `"data.taskId"`），用 `.split(".")` 逐层取值。`_resolve_path` 是一个简单的辅助函数：

```python
def _resolve_path(data, path):
    for key in path.split("."):
        if isinstance(data, dict):
            data = data.get(key)
        else:
            return None
    return data
```

## 5. 决策指南

### 5.1 机制选择

```
是否需要全自动（Agent 独立完成，用户不介入）？
│
├── 否 → 方案四（人机协作，第 9 节）
│       理由：零代码改动，不挑战任何保活机制
│
└── 是 → MCP server 是否支持 Webhook 回调？
         │
         ├── 是 → 方案五（Webhook 回调，第 10 节）
         │       理由：零 Hermes 改动，全异步，延迟最小
         │
         └── 否 → 你能控制 MCP server？
                  ├── 是，且 server 支持 SSE → 方案三（SSE Push）
                  │       理由：实时进度，单次 call_tool
                  │
                  ├── 是，不支持 SSE → 方案一（Server 端阻塞）
                  │       理由：最简单，server 内部轮询
                  │
                  └── 否 → Server 提供了 status 查询 tool？
                           ├── 是 → 方案二（Handler 端轮询）
                           │       理由：Handler 配置化，server 不改
                           │
                           └── 否 → 本文档不适用
                                   需要 Agent 层自行轮询或 cronjob 替代
```

### 5.2 部署方式选择

```
需要改动 Hermes 核心代码（mcp_tool.py）？
├── 是 → 直接修改方案（第 3、4、6 节）
│       将所有改动写在 mcp_tool.py、delegate_tool.py 中
│
└── 否 → 插件化部署（第 7 节）
        不改核心文件，通过 Plugin 注册 `async_` 前缀的新 tool
        原始 MCP tool 和 async tool 可同进程并存
```

## 6. 两种方案共同的 Hermes 基础设施改动

无论选方案一还是方案二，`_run_on_mcp_loop` 阻塞期间都需要周期性触发 activity callback，防止网关和 delegate_task 的保活机制误判。

### 6.1 `_run_on_mcp_loop` 加 activity touch

当前 `_run_on_mcp_loop` 的轮询循环只检查 `is_interrupted()` 和 `future.result(timeout=0.1)`，不调用 activity callback。在长时间等待期间，agent 的 `_last_activity_ts` 持续增长，导致网关 30 分钟闲时超时。

修改 `mcp_tool.py` 中的 `_run_on_mcp_loop`：

```python
def _run_on_mcp_loop(coro_or_factory, timeout: float = 30):
    # ... 现有初始化逻辑 ...

    _last_touch = time.monotonic()

    while True:
        if is_interrupted():
            future.cancel()
            raise InterruptedError(...)

        # ── 新增：周期性 activity touch ──
        _now = time.monotonic()
        if _now - _last_touch >= 10.0:
            _last_touch = _now
            try:
                from tools.environments.base import _get_activity_callback
                cb = _get_activity_callback()
                if cb:
                    elapsed = int(_now - start_time)
                    cb(f"MCP tool call in progress ({elapsed}s elapsed)")
            except Exception:
                pass

        # ... 现有 future.result(timeout=0.1) 逻辑 ...
```

仿照 `terminal` 工具中 `touch_activity_if_due` 的模式——每 10 秒向 agent 报告一次 activity，网关超时计时器持续被重置。

### 6.2 delegate_task 心跳检测加 `seconds_since_activity` 判定

**改动位置：** `delegate_tool.py`，`_run_single_child` 内的 `_heartbeat_loop` 函数。

当前心跳只检查 `api_call_count` 和 `current_tool` 是否变化来判断子 agent 是否卡死。对于长时间执行的 MCP 调用，这两个值都不变，导致 20 分钟后心跳停止，进而父 agent 被网关超时杀死。

修改 `_heartbeat_loop` 中 stale 判定逻辑：

```python
# delegate_tool.py，_heartbeat_loop 函数内
child_summary = child.get_activity_summary()
child_tool = child_summary.get("current_tool")
child_iter = child_summary.get("api_call_count", 0)
child_idle = child_summary.get("seconds_since_activity", 0)

# 如果子 agent 最近有 activity（工具内部的 _run_on_mcp_loop 在周期性 touch），
# 不计入 stale
if child_idle < _HEARTBEAT_INTERVAL * 2:   # < 60s
    _stale_count[0] = 0
else:
    _stale_count[0] += 1
```

这样配合 6.1 的 activity touch，子 agent 的 `seconds_since_activity` 始终 < 10s，心跳不会误判为卡死。

### 6.3 配置项汇总

```yaml
# ~/.hermes/config.yaml

# 方案一需要
mcp_servers:
  my-server:
    timeout: 10800

# 方案二需要
mcp_servers:
  my-server:
    timeout: 10800
    async_tools:
      batch_start:
        polls: "batch_status"
        task_id_path: "task_id"
        done_field: "status"
        done_value: "done"

# delegate_task 场景都需要
delegation:
  child_timeout_seconds: 10800
```

## 7. 插件化部署方案

如果不希望修改 `mcp_tool.py` 等核心文件，可以将异步逻辑封装为独立插件，通过 Profile 机制按需启用。

### 7.1 为什么可以这样做

插件不替换原始 MCP tool，而是注册**全新的 tool**（用不同名称、不同 toolset）。Agent 同时看到原始版本和 async 版本，按需选用。

```
registry._tools["batch_start"]       → 原始 MCP handler（mcp_tool.py，不改）
registry._tools["async_batch_start"]  → async handler（插件提供）
```

原始 `mcp_tool.py` 完全不动。插件的新 tool 注册在独立的 `mcp-async` toolset 中，通过 Profile 的 toolset enable/disable 控制哪些 profile 能看到它。

**不要求独立进程。** 原始 tool 和 async tool 是不同的注册条目（不同 name、不同 toolset），同进程共存无冲突。

### 7.2 插件结构

```
plugins/mcp-async/
├── plugin.yaml          # 插件声明
└── __init__.py           # 插件入口 + async handler 实现
```

**plugin.yaml：**

```yaml
name: MCP Async Tools
description: 为 MCP 异步长任务提供 Server 端阻塞或 Handler 端轮询支持。注册新 tool（async_ 前缀），与原始 MCP tool 并存。
version: "1.0.0"
kind: tool
```

**__init__.py 核心逻辑：**

```python
import json
import asyncio
import time
import logging

logger = logging.getLogger(__name__)

def register(ctx):
    """插件入口。从 mcp_servers 配置读取 async_tools，
    对每个标记为异步的工具注册一个新的 async_ 前缀版本。"""

    from tools.registry import registry

    config = ctx.config or {}
    mcp_config = config.get("mcp_servers", {})

    if not mcp_config:
        logger.debug("mcp-async: no mcp_servers configured")
        return

    for server_name, server_cfg in mcp_config.items():
        async_tools_cfg = server_cfg.get("async_tools", {})
        if not async_tools_cfg:
            continue

        for tool_name, tool_cfg in async_tools_cfg.items():
            async_tool_name = f"async_{tool_name}"
            tool_timeout = server_cfg.get("timeout", 120)

            # 注册新 tool（不 deregister 原始版本）
            registry.register(
                name=async_tool_name,
                toolset="mcp-async",
                schema={
                    "name": async_tool_name,
                    "description": (
                        f"[Async] 异步调用 {server_name} 的 {tool_name}。"
                        f"启动远端任务后等待完成（可能耗时数十分钟到数小时），"
                        f"完成后返回最终结果。对于短任务请使用原始 {tool_name}。"
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
                handler=_make_async_handler(
                    server_name, tool_name, tool_cfg, tool_timeout
                ),
            )
            logger.info(
                "mcp-async: registered async wrapper '%s' for '%s/%s'",
                async_tool_name, server_name, tool_name
            )


def _make_async_handler(server_name, tool_name, tool_cfg, tool_timeout):
    """构建异步 MCP 工具处理器。

    支持两种模式：
    - 方案一（server 端阻塞）：如果 tool_cfg 只有 mode: "blocking"
    - 方案二（handler 端轮询）：如果 tool_cfg 包含 polls/task_id_path/done_field
    """
    from tools.mcp_tool import _servers, _run_on_mcp_loop
    from tools.environments.base import _get_activity_callback

    def _handler(args, **kwargs):
        server = _servers.get(server_name)
        if not server or not server.session:
            return json.dumps({
                "error": f"MCP server '{server_name}' is not connected"
            })

        async def _call():
            # 1. 调启动工具
            async with server._rpc_lock:
                start_result = await server.session.call_tool(
                    tool_name, arguments=args
                )

            mode = tool_cfg.get("mode", "polling")

            if mode == "blocking":
                # 方案一：server 端阻塞，start_result 就是最终结果
                return _format_result(start_result)

            # 方案二：handler 端轮询
            start_data = json.loads(start_result.content[0].text)
            task_id = _resolve_path(start_data, tool_cfg["task_id_path"])
            polls_tool = tool_cfg["polls"]
            done_field = tool_cfg["done_field"]
            done_value = tool_cfg["done_value"]
            poll_interval = tool_cfg.get("poll_interval", 60)
            task_id_param = tool_cfg.get("task_id_param", "task_id")

            while True:
                await asyncio.sleep(poll_interval)
                async with server._rpc_lock:
                    status_result = await server.session.call_tool(
                        polls_tool,
                        arguments={task_id_param: task_id}
                    )
                status_data = json.loads(status_result.content[0].text)
                done = _resolve_path(status_data, done_field)
                if done == done_value:
                    return _format_result(status_result, task_id=task_id)

        # 使用 _run_on_mcp_loop 的修改版本（带 activity touch）
        return _run_on_mcp_loop_with_activity(_call, tool_timeout)

    return _handler


def _run_on_mcp_loop_with_activity(coro_factory, timeout):
    """_run_on_mcp_loop 的扩展版本，在等待期间周期性调用 activity callback
    防止网关 30 分钟闲时超时。"""
    from tools.mcp_tool import _mcp_loop, _lock
    from tools.interrupt import is_interrupted
    from agent.async_utils import safe_schedule_threadsafe
    from tools.environments.base import _get_activity_callback
    import concurrent.futures

    with _lock:
        loop = _mcp_loop
    if loop is None or not loop.is_running():
        raise RuntimeError("MCP event loop is not running")

    future = safe_schedule_threadsafe(coro_factory(), loop)
    start_time = time.monotonic()
    deadline = start_time + timeout
    _last_touch = start_time

    while True:
        if is_interrupted():
            future.cancel()
            raise InterruptedError("User sent a new message")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            future.cancel()
            raise TimeoutError(
                f"Async MCP call timed out after {timeout}s"
            )

        # ── Activity touch（防网关超时的核心改动）──
        _now = time.monotonic()
        if _now - _last_touch >= 10.0:
            _last_touch = _now
            try:
                cb = _get_activity_callback()
                if cb:
                    elapsed = int(_now - start_time)
                    cb(f"Async MCP call in progress ({elapsed}s elapsed)")
            except Exception:
                pass

        try:
            return future.result(timeout=min(0.1, remaining))
        except concurrent.futures.TimeoutError:
            continue


def _resolve_path(data, path):
    """从嵌套 JSON 中按点分隔路径取值。"""
    for key in path.split("."):
        if isinstance(data, dict):
            data = data.get(key)
        else:
            return None
    return data


def _format_result(result, task_id=None):
    """将 MCP CallToolResult 格式化为 JSON 字符串。"""
    parts = []
    for block in (result.content or []):
        if hasattr(block, "text") and block.text:
            parts.append(block.text)
    text = "\n".join(parts)
    payload = json.loads(text) if text else {}
    if task_id:
        return json.dumps({"task_id": task_id, "result": payload})
    return json.dumps({"result": payload})
```

### 7.3 Profile 配置

```yaml
# ~/.hermes/config.yaml

profiles:
  # 默认 profile：不使用插件，只有原始 MCP 工具
  default:
    plugins: []
    mcp_servers:
      my-batch-server:
        url: "https://batch.example.com/mcp"
        timeout: 120

  # 异步 batch profile：加载 mcp-async 插件，同时启用原始和 async toolset
  batch-worker:
    plugins: ["mcp-async"]
    mcp_servers:
      my-batch-server:
        url: "https://batch.example.com/mcp"
        timeout: 10800   # 3 小时
        async_tools:
          batch_start:
            mode: "polling"               # "polling" 或 "blocking" 或 "sse_push"
            polls: "batch_status"          # 方案二：状态查询 tool
            task_id_path: "task_id"
            done_field: "status"
            done_value: "done"
            poll_interval: 60
          # 方案一只需要：
          # mode: "blocking"
          # 方案三：
          # mode: "sse_push"
    tools:
      default:
        enabled:
          - "mcp-my-batch-server"   # 原始 MCP tool（短任务）
          - "mcp-async"              # 异步包装 tool（长任务）
```

`batch-worker` profile 的 Agent 同时看到两个工具：
- `batch_start` —— 原始 MCP（短任务，超时 120s）
- `async_batch_start` —— 插件提供的异步版本（长任务，超时 3h）

Agent 根据任务耗时自行选择。

### 7.4 插件方式的边界

**不改的文件：**
- `mcp_tool.py` —— 完全不动，原始 tool 继续正常工作
- `model_tools.py` —— 工具调度不变

**仍需改的（第 6 节）：**
- `delegate_tool.py` 心跳加 `seconds_since_activity` 判定 —— 必须改，这是保活链路的一部分

**不需要的条件：**
- 不要求独立进程。原始 tool 和 async tool 是不同的注册条目，同进程共存无冲突

**注意：**
- 插件内部需要访问 `mcp_tool` 的模块级变量（`_servers`、`_mcp_loop`、`_lock`），这些是私有 API，未来可能变动
- Agent 需要能区分短任务和长任务场景，选择正确的工具——这通过 tool description 中的明确说明来引导

## 8. 方案三：SSE Push 等待

### 8.1 原理

方案一和方案二都在 `call_tool` 的 response 中拿到最终结果。方案三不同：server 收到 `call_tool` 后**立即返回** `{task_id}`，然后通过 SSE channel 持续推送 progress 和 completion notification。Handler 在拿到初始 response 后不返回，而是继续等待 server 推送的"完成"notification。

```
Agent                  MCP Server (SSE)         远端系统
  │                        │                       │
  ├── call_tool("batch_start") ─────────────────→│
  │   ← {task_id, status:"queued"}  ← 1 秒        │
  │                        │                       │
  │   handler 继续等待      │                       │
  │                        │── 启动任务 ──────────→│
  │                        │   ← {task_id}          │
  │                        │                       │
  │   ← notification: {progress: 10%} ← SSE push   │
  │   ← notification: {progress: 50%} ← SSE push   │
  │   ← notification: {status: "done", result}     │
  │                        │                       │
  │   handler 返回结果      │                       │
```

与方案一的区别：方案一是 server 在 `call_tool` 内部阻塞 3 小时不返回。方案三是 server 立即返回，然后通过独立 notification 推送结果。

与方案二的区别：方案二是 handler 主动调 `call_tool("batch_status")` 轮询。方案三是 server 主动推送，handler 被动等待。不需要反复调用 `call_tool`，也不需要在 handler 里配置轮询间隔。

### 8.2 MCP Server 接口约定

需要：

1. **启动 tool** —— 立即返回 task_id
   ```
   batch_start(params) → {"task_id": "...", "status": "queued"}
   ```

2. **自定义 notification** —— server 在 SSE channel 上主动推送。MCP 协议层通过 JSON-RPC notification 发送，内容由 server 自定义：
   ```json
   {"jsonrpc": "2.0", "method": "notifications/custom", "params": {"task_id": "abc", "progress": 50}}
   {"jsonrpc": "2.0", "method": "notifications/custom", "params": {"task_id": "abc", "status": "done", "result": {...}}}
   ```

3. **SSE transport** —— server 必须支持 SSE（`transport: sse`），因为 HTTP/stdio 不支持 server 主动推送。

### 8.3 Hermes 侧改动

#### 8.3.1 `mcp_tool.py` 加 notification hook 扩展点

当前 `MCPServerTask._make_message_handler` 对未知 notification 走 `case _: pass` 静默丢弃。插件需要一个钩子来接收自定义 notification。

**这是方案三对 `mcp_tool.py` 唯一的侵入点，也是三方案中最小的核心文件改动（~12 行 vs 方案二的 ~55 行）。** 它不改变现有 handler 构造逻辑，不改变工具注册流程，只在 `_make_message_handler` 的 match 块末尾增加 dispatch。这个扩展点对上游有通用价值——任何插件都能通过它监听 MCP server 的自定义通知。

改动点：

在 `MCPServerTask.__init__` 中添加：

```python
# mcp_tool.py MCPServerTask.__init__
self._notification_hooks: list = []
```

在类上添加方法：

```python
# mcp_tool.py MCPServerTask
def add_notification_hook(self, hook):
    """注册自定义 notification 回调。插件通过此钩子接收 server→client 通知。"""
    self._notification_hooks.append(hook)
```

在 `_make_message_handler` 的 `case _: pass` 处改为：

```python
# mcp_tool.py _make_message_handler，match 块末尾
case _:
    for hook in self._notification_hooks:
        try:
            hook(message.root)
        except Exception:
            pass
```

#### 8.3.2 插件实现

插件在注册时：
1. Deregister 原始 MCP tool，register async handler（与方案二插件相同）
2. 在 handler 中，`call_tool` 获取 task_id 后不立即返回
3. 创建一个 `asyncio.Event`，注册到 `MCPServerTask` 的 notification hook
4. 等待 event（同时周期性调 activity touch）
5. server push 完成 notification → hook 设置 event → handler 返回结果

```python
# plugins/mcp-async/__init__.py 中 SSE push 模式的 handler

def _make_sse_push_handler(server_name, tool_name, tool_cfg, tool_timeout):
    from tools.mcp_tool import _servers
    from tools.environments.base import _get_activity_callback

    def _handler(args, **kwargs):
        server = _servers.get(server_name)
        if not server or not server.session:
            return json.dumps({"error": f"MCP server '{server_name}' is not connected"})

        done_field = tool_cfg["done_field"]
        done_value = tool_cfg["done_value"]
        task_id_path = tool_cfg.get("task_id_path", "task_id")

        # 创建 event 用于等待 server push 的完成 notification
        completion_event = asyncio.Event()
        final_result = {}
        current_task_id = [None]

        def _notification_hook(notification):
            """当 server push notification 时被调用。
            检查是否为当前 task 的完成通知，若是则设置 event。"""
            if not isinstance(notification, dict):
                return
            notif_task_id = _resolve_path(notification, task_id_path)
            if task_id_path and notif_task_id != current_task_id[0]:
                return
            done = _resolve_path(notification, done_field)
            if done == done_value:
                final_result["data"] = notification
                completion_event.set()

        async def _call():
            # 1. 调启动 tool
            async with server._rpc_lock:
                start_result = await server.session.call_tool(tool_name, arguments=args)
            start_data = json.loads(start_result.content[0].text)
            task_id = _resolve_path(start_data, task_id_path) if task_id_path else None
            current_task_id[0] = task_id

            # 2. 注册 notification hook
            server.add_notification_hook(_notification_hook)
            try:
                # 3. 等待 server push 完成 notification
                while not completion_event.is_set():
                    await asyncio.sleep(1)
            finally:
                try:
                    server._notification_hooks.remove(_notification_hook)
                except ValueError:
                    pass

            return json.dumps(final_result.get("data", {}))

        return _run_on_mcp_loop_with_activity(_call, tool_timeout)

    return _handler
```

### 8.4 Profile 配置

```yaml
profiles:
  sse-worker:
    plugins: ["mcp-async"]
    mcp_servers:
      my-batch-server:
        url: "https://batch.example.com/sse"
        transport: sse               # 必须使用 SSE transport
        timeout: 10800
        async_tools:
          batch_start:
            mode: "sse_push"          # 方案三
            done_field: "status"
            done_value: "done"
            task_id_path: "task_id"   # 可选：用于匹配 notification 到对应 task
```

### 8.5 方案三的边界

**优势：**
- 实时进度推送，用户体验最好
- 单次 `call_tool`，不消耗额外的 MCP 请求
- 不需要配置轮询间隔

**限制：**
- Server 必须使用 SSE transport（`transport: sse`）
- 需要 `mcp_tool.py` 增加 notification hook 扩展点（~12 行改动），其余都在插件内
- MCP 规范中自定义 notification 的标准化程度不高，不同 server 的 notification 格式可能不同
- 插件 `_run_on_mcp_loop_with_activity` 仍需 activity touch（同第 6.1 节）

## 9. 方案四：人机协作模式

### 9.1 思路

前三种方案的目标都是「Agent 全自动等待任务完成」。方案四换一个角度：**不需要全自动。** 让 Agent 提交任务后正常结束 session，由人工在合适时机触发下一步。

```
Session 1（启动任务）
  用户："帮我执行 batch 处理"
  Agent 调 MCP batch_start → {task_id, status: "queued"}
  Agent 写 todo："[in-progress] batch 任务 abc123 — 等待远端完成"
  Agent 回："已提交 batch 任务 abc123，预计 2 小时。完成后告诉我，我继续处理。"
  Session 结束

【2 小时后】

Session 2（检查并继续）
  用户："batch abc123 怎么样了"
  Agent 调 MCP batch_status(task_id="abc123") → {status: "done", result: ...}
  Agent 更新 todo："[completed] batch 任务 abc123"
  Agent 拿到结果 → 继续 workflow 下一步
```

### 9.2 为什么可行

当前 Hermes 已有的机制完全可以支撑这个模式：

**1. Session 持久化**

SessionDB 保存完整对话历史。用户通过 `/resume` 或直接继续对话回到同一个 session，Agent 看到完整上下文——包括之前启动 batch 时拿到的 task_id。

**2. Todo 工具**

Agent 启动 batch 后写一条 todo，记录任务状态和 task_id。下次 session 开始时 system prompt 中包含 todo 列表，Agent 知道有一个未完成的任务需要检查。

**3. 无超时风险**

Session 1 的 MCP 调用只需 1 秒（拿到 task_id）。Session 2 的 MCP 调用也只需 1 秒（查询状态）。从不出现「一次工具调用阻塞数小时」的情况——网关、delegate 的所有保活机制都不触发。

### 9.3 如何引导 Agent 采用这个模式

通过 Skill 或 System Prompt 告诉 Agent 这类工具的正确使用方式：

```markdown
## 异步任务处理规则

当调用 batch_start 等会启动远端长任务的 MCP 工具时：

1. 调用工具启动任务，拿到 task_id
2. 用 todo 工具记录："[in-progress] {任务描述} — task_id: {task_id}"
3. 告诉用户任务已提交、预计耗时、task_id
4. 不要循环轮询——正常结束当前轮次

当用户告知任务完成或要求检查进度时：
1. 调用 batch_status(task_id) 检查状态
2. 如果完成，更新 todo 为 completed，拿到结果继续处理
3. 如果仍在运行，告诉用户当前状态和预计剩余时间
```

### 9.4 优缺点

**优势：**
- **零代码改动**——不碰 Hermes 核心代码、不改 MCP server、不需要插件
- **零超时风险**——每次 MCP 调用都是秒级
- **用户可控**——可以在继续之前确认中间结果、修正参数、或取消
- **天然适应长任务**——2 小时和 20 小时没有区别

**劣势：**
- 不是全自动——需要用户主动触发下一步
- Agent 需要在 session 之间记住状态——依赖 todo 工具和对话历史
- 不适合对延迟敏感的自动化 pipeline

### 9.5 与其他方案的关系

方案四不需要任何技术改造。如果后续决定升级为全自动，可以在方案四的基础上叠加方案一、二、三中的任何一个——改动量不受影响。

```
先落地方案四（零成本） → 验证场景 → 需要全自动时再加方案一/二/三/五
```

## 10. 方案五：Webhook 回调模式

### 10.1 思路

方案一至三都在解决「Hermes 怎么等 MCP」。方案四是「不等了，让人来触发」。方案五换一个方向：**不等了，让 MCP 来通知 Hermes。**

```
Agent 调 MCP batch_start → {task_id}
       同时传递：{session_id, callback_url, api_key}

MCP Server 启动任务，记录 callback 信息
Agent 回："已提交，完成后自动继续"
Session 结束

【MCP Server 的任务在远端执行，2 小时后完成】

MCP Server POST callback_url → Hermes API Server
  Body: {message: "[System] Batch task abc123 completed: {result}"}

Hermes 收到请求 → 加载 session 对话历史 → 注入消息 → Agent 继续 workflow

用户收到 Agent 的最终结果（整个过程用户只看到一次交互）
```

### 10.2 为什么可行 — Hermes 已有的基础设施

API Server 已经提供了 `POST /api/sessions/{session_id}/chat` 端点：

```
POST /api/sessions/{session_id}/chat
Authorization: Bearer <API_SERVER_KEY>
Content-Type: application/json

{
  "message": "[System] Batch task abc123 completed. Result: ..."
}
```

这个端点做的事：
1. 从 SessionDB 加载该 session 的完整对话历史
2. 用传入的 `message` 作为新的用户消息
3. 创建 Agent 并执行 `run_conversation(message, conversation_history=history)`
4. 返回 Agent 的响应

**这就是 Hermes 原生的「外部注入消息 → 唤醒 Agent」机制，不需要新增任何端点。**

### 10.3 MCP Server 侧的约定

MCP server 的启动 tool 需要接受三个额外参数：

```
batch_start(params, session_id, callback_url, api_key)
  → {task_id, status: "queued"}
```

当远端任务完成后，MCP server 执行：

```python
import httpx

async def on_task_complete(task_id, result):
    await httpx.AsyncClient().post(
        callback_url,
        json={"message": f"[System] Task {task_id} completed. Result: {result}"},
        headers={"Authorization": f"Bearer {api_key}"}
    )
```

### 10.4 Hermes 侧的引导

Agent 需要知道在调用这类 MCP 工具时传 callback 参数。通过 Skill 或 System Prompt：

```markdown
## 异步 MCP 任务处理规则

当调用会启动远端长任务的 MCP 工具时：

1. 获取当前 session_id（从上下文或工具返回中获取）
2. 构造 callback_url: {API_SERVER_BASE_URL}/api/sessions/{session_id}/chat
3. 将 session_id、callback_url、api_key 作为参数传给 MCP 工具
4. 告诉用户任务已提交
5. 不要等待——正常结束当前轮次

MCP server 将在任务完成后自动调用 callback_url，
注入完成消息到当前 session，Agent 会被自动唤醒继续处理。
```

### 10.5 安全考量

| 风险 | 缓解 |
|------|------|
| callback_url 中的 api_key 泄露给 MCP server | 使用独立的限权 API key（只允许调用 chat endpoint）；或短期 token |
| MCP server 不回调（任务完成但丢失） | 同时写 todo 记录 task_id，用户可手动触发检查 |
| 回调消息伪造 | API Server 的 Bearer 鉴权 |
| 回调时 session 已过期/删除 | 回调失败，todo 作为 fallback |

### 10.6 优缺点

**优势：**
- **零 Hermes 核心代码改动**——不需要改 `mcp_tool.py`、`delegate_tool.py`、`conversation_loop.py`
- 完全异步——Agent session 正常结束，不占用任何资源
- MCP server 完成即回调，延迟最小（不需要轮询间隔）
- 利用已有的 API Server 基础设施，不需要新端点

**劣势：**
- MCP server 需要支持 webhook 回调——它能 POST HTTP 请求
- 需要 MCP server 接受 callback 参数——如果 server 不受控制则不可行
- 安全模型需要仔细设计（API key 传递给第三方）
- Session 必须在回调时仍然存在

### 10.7 Webhook + Todo：互为补充

方案五的 webhook 是主路径，方案四的 todo 是降级路径。两者结合构成一个完整的可靠性模型：

```
Agent 调 MCP batch_start(params, session_id, callback_url, api_key)
  │
  ├── 写 todo："[in-progress] batch 任务 abc123
  │              task_id: abc123
  │              webhook: 已注册
  │              提交时间: 2026-06-12 14:30"
  │
  └── 回用户："已提交 batch abc123，预计 2 小时。"

【情况 A：Webhook 成功（正常路径）】
  MCP server 回调 → Hermes 注入消息 → Agent 被唤醒
  Agent 看到对话历史 + 新消息 "Task abc123 completed"
  Agent 检查 todo → 找到 abc123 → 标记 [completed]
  Agent 那结果继续 workflow

【情况 B：Webhook 失败（降级路径）】
  用户 2 小时后回来说："batch abc123 还没好？"
  Agent 查 todo → 找到 "[in-progress] batch abc123, task_id: abc123"
  Agent 调 MCP batch_status(task_id="abc123") → {status: "done"}
  Agent："已经完成了！webhook 可能没触发，但结果在这：..."
  Agent 标记 todo [completed]，继续 workflow
```

**Todo 在这里扮演三个角色：**

| 角色 | 说明 |
|------|------|
| **状态记录** | 记录 task_id、提交时间、webhook 状态——跨 session 持久化 |
| **降级 fallback** | webhook 失败时，用户/Agent 可以从 todo 中找到 task_id 手动查询 |
| **可观测性** | 用户随时 `/todo` 看到有哪些任务在跑、哪些等待确认 |

**实现要点：**

Agent 需要在调用 MCP 工具时同时维护 todo。这通过 System Prompt / Skill 引导即可，不需要改代码：

```markdown
## MCP 长任务处理规则

当调用 batch_start 等会启动远端长任务的 MCP 工具时：

1. 将 session_id 和 callback_url 传给 MCP 工具（启用 webhook）
2. 立即用 todo 工具记录：
   - title: "batch 任务 {task_id}"
   - content: 包含 task_id、提交时间、webhook 状态、预计耗时
3. 告诉用户任务已提交
4. 不要等待——正常结束当前轮次

当 session 重新激活时（无论是 webhook 回调还是用户主动发消息）：
1. 检查 todo 列表中的 [in-progress] 项
2. 对每个未完成的 batch，检查是否有新消息表明已完成
3. 如果 webhook 未触发但有 task_id，主动调用 batch_status 查询
4. 完成后更新 todo 为 [completed]
```

这个模式不需要任何 Hermes 代码改动——todo 工具已经存在，Agent 只需要被引导正确使用它。
