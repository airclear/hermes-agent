# Profile 模型配置

每个 profile 的 `config.yaml` 可以配置两组模型来源：自定义端点（`providers`）和自定义模型条目（`custom_providers`）。两者都会出现在 `/model` 挑选器中。

---

## 1. 主模型（必需）

```yaml
model:
  provider: openrouter          # 或 custom / anthropic / deepseek / ...
  base_url: https://...         # custom provider 时需要
  api_key: sk-...               # custom provider 时需要
  default: claude-sonnet-4.6    # 对话默认使用的模型
```

`default` 只能配一个。启动后可通过 `/model` 临时切换。

---

## 2. custom_providers — 自定义模型条目

最常用的方式。通过 `hermes model add` 创建，也支持手写。

```yaml
custom_providers:
  - name: "Ollama — qwen3-coder"        # 挑选器显示名称
    provider: ollama                     # provider 标识
    base_url: http://localhost:11434/v1  # API 端点（必填）
    api_key: ollama                      # API key
    model: qwen3-coder                   # 当前激活的模型
    models:                              # 该端点下所有可用模型（dict）
      qwen3-coder: {}
      glm-5.1:
        context_length: 131072           # 可选：覆盖 context length
      deepseek-r1:
        context_length: 131072
        max_output: 32768                # 可选：最大输出 token 数

  - name: "云代理 — gpt-5.4"
    provider: custom
    base_url: https://proxy.example.com/v1
    api_key: sk-xxx
    model: gpt-5.4
    models:
      gpt-5.4: {}
      claude-opus-4.7: {}
```

### 关键字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 挑选器显示名。`"端点 — 模型"` 格式，同端点条目自动合并 |
| `provider` | 是 | provider slug，`custom` / `ollama` / `openrouter` 等 |
| `base_url` | 是 | API 端点地址 |
| `api_key` | 是 | 认证 key |
| `model` | 否 | 当前设为默认的模型 |
| `models` | 否 | 模型清单。dict 格式：`{id: {context_length, max_output, ...}}` |
| `api_mode` | 否 | `chat_completions` / `anthropic_messages` / `codex_responses` |

### models 子字段（可选）

| 字段 | 说明 |
|---|---|
| `context_length` | 覆盖模型的 context 窗口大小 |
| `max_output` | 覆盖最大输出 token 数 |
| `reasoning` | `true` / `false`，标记为思考模型 |
| `vision` | `true` / `false`，标记为视觉模型 |

---

## 3. providers — 自定义端点

定义独立于内置 provider 的自定义端点，支持自动探测模型列表。

```yaml
providers:
  my-ollama:
    name: "本地 Ollama"                  # 挑选器显示名（可选，默认用 key）
    base_url: http://localhost:11434/v1
    api_key: ollama
    discover_models: true                 # 自动探测 /v1/models（默认 true）
    models:                               # 手动指定模型（discover 失败时用）
      qwen3-coder: {}
      deepseek-r1: {}

  internal-proxy:
    name: "内网代理"
    base_url: https://llm.internal.example.com/v1
    api_key: sk-internal-xxx
    discover_models: false                # 禁用自动探测，只用下面列表
    models:
      gpt-5.4: {}
      claude-sonnet-4.6: {}
      deepseek-v4-pro:
        context_length: 200000
```

### 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 否 | 挑选器显示名，不填则用 key |
| `base_url` | 是 | API 端点地址 |
| `api_key` | 是 | 认证 key |
| `key_env` | 否 | 从环境变量读 key，如 `MY_API_KEY` |
| `discover_models` | 否 | `true`（默认）：调 `/v1/models` 拉模型列表；`false`：只用 `models` 字段 |
| `models` | 否 | 手动模型清单，dict 或 list 格式 |
| `model` | 否 | 默认模型（等同于 `default_model`） |

---

## 4. 回退链（可选）

主模型不可用时按顺序尝试：

```yaml
fallback_providers:
  - provider: deepseek
    model: deepseek-v4-pro
    base_url: https://api.deepseek.com
    api_key: sk-...
  - provider: openrouter
    model: openai/gpt-5.4-mini
```

---

## 5. 辅助任务模型（可选）

每个子任务独立指定模型，`provider: auto` 则复用主 provider：

```yaml
auxiliary:
  compression:                         # 上下文压缩
    provider: auto
    model: google/gemini-3-flash-preview
  vision:                              # 图片识别
    provider: openrouter
    model: google/gemini-3-flash-preview
  embedding:                           # 向量嵌入
    provider: auto
    model: ""
```

---

## 完整示例

```yaml
model:
  provider: openrouter
  default: anthropic/claude-sonnet-4.6

providers:
  local-llm:
    name: "本地模型"
    base_url: http://localhost:11434/v1
    api_key: ollama
    models:
      qwen3-coder: {}
      deepseek-r1:
        context_length: 131072

custom_providers:
  - name: "Ollama — qwen3-coder"
    provider: ollama
    base_url: http://localhost:11434/v1
    api_key: ollama
    model: qwen3-coder
    models:
      qwen3-coder:
        context_length: 32768
      glm-5.1:
        context_length: 131072

fallback_providers:
  - provider: deepseek
    model: deepseek-v4-pro
    base_url: https://api.deepseek.com
    api_key: sk-...

auxiliary:
  compression:
    provider: auto
    model: google/gemini-3-flash-preview
```

配置后运行 `hermes model` 或对话中输入 `/model` 即可看到这些模型出现在挑选器中。
