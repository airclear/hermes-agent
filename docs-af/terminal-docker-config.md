# Terminal Docker Backend — 宿主机目录映射

## 概述

`terminal.backend: docker` 时，所有 shell 命令在 Docker 容器内执行。容器有自己独立的文件系统，默认看不到宿主机文件。本文说明如何把宿主机目录映射进容器。

## 核心机制

三个互相独立的挂载途径，可以同时使用：

| 机制 | 配置项 | 挂载到容器 | 用途 |
|---|---|---|---|
| A. 项目目录自动挂载 | `cwd` + `docker_mount_cwd_to_workspace: true` | `/workspace` | 把宿主机项目目录给 agent 当工作区 |
| B. 持久化自动挂载 | `container_persistent: true`（默认） | `/workspace` 和 `/root` | 跨会话保留容器文件系统状态 |
| C. 手动卷挂载 | `docker_volumes` | 你指定的任意路径 | 共享上传/下载/缓存/数据目录 |

**优先级**：如果 `docker_volumes` 里已有 `:/workspace` 的条目，A 和 B 的 `/workspace` 挂载都会被跳过来避免冲突。

---

## 机制 A — 项目目录自动挂载

把宿主机的某个目录挂进容器 `/workspace` 并设为工作目录。

```yaml
terminal:
  backend: docker
  cwd: /Users/airclear/projects/myapp          # 宿主机项目路径
  docker_mount_cwd_to_workspace: true           # 开启自动挂载
```

容器内效果：

```
docker run -v /Users/airclear/projects/myapp:/workspace -w /workspace ...
```

agent 的 `terminal()` 命令在容器 `/workspace` 执行，实际读写的是宿主机 `/Users/airclear/projects/myapp`。

### cwd 值的分辨率

| 运行模式 | cwd 未设置/占位符时的默认值 | 来源 |
|---|---|---|
| CLI 交互 (`hermes`) | 进程当前目录 `os.getcwd()` | 你在哪个目录敲的命令 |
| Gateway / Cron | `Path.home()`（用户 home 目录） | `gateway/run.py` 的 env bridge |

Gateway 下如果要指定具体项目，**必须显式写 `cwd`**，不能靠 `os.getcwd()`：

```yaml
terminal:
  backend: docker
  cwd: /Users/airclear/projects/myapp
  docker_mount_cwd_to_workspace: true
```

### cwd 类型判断

`terminal_tool.py` 根据路径前缀自动判断是主机路径还是容器内路径：

| 前缀 | 判定 | 行为 |
|---|---|---|
| `/Users/`、`/home/`、`C:\` | 宿主机路径 | 配合 `docker_mount_cwd_to_workspace` 自动挂载 |
| `/tmp/`、`/workspace/`、`/root/` | 容器内路径 | 不触发挂载，直接在容器内使用 |
| 相对路径（`.`、`src/`） | 无效 | 容器后端下被忽略，回退到默认值 |

---

## 机制 B — 持久化自动挂载

```yaml
terminal:
  container_persistent: true    # 默认值，跨会话持久化
```

开启后在宿主机 `~/.hermes/sandboxes/docker/<task_id>/` 下创建两个目录：

```
~/.hermes/sandboxes/docker/<task_id>/
  workspace/     →  容器 /workspace    （读写）
  home/          →  容器 /root         （读写）
```

容器重启后文件不会丢。关闭则使用 tmpfs（内存盘，容器销毁即丢失）。

---

## 机制 C — 手动卷挂载 (`docker_volumes`)

完全由你控制挂载什么、挂到哪里。

```yaml
terminal:
  docker_volumes:
    # 读写挂载
    - /Users/airclear/shared/uploads:/uploads
    - /Users/airclear/shared/outputs:/outputs

    # 只读挂载
    - /Users/airclear/reference-data:/data:ro

    # 缓存复用（pip/nvm/pyenv 不用每次下载）
    - /Users/airclear/.cache:/root/.cache

    # SSH agent socket（容器内 git push 免密）
    - /run/user/1000/ssh-agent.sock:/ssh-agent.sock
```

等同于 `docker run -v host:container`。

---

## 完整配置示例

```yaml
terminal:
  backend: docker
  cwd: /Users/airclear/projects/myapp
  timeout: 180

  # 把项目目录挂进 /workspace 当工作目录
  docker_mount_cwd_to_workspace: true

  # 额外挂载
  docker_volumes:
    - /Users/airclear/shared/data:/data
    - /Users/airclear/shared/outputs:/outputs
    - /Users/airclear/.cache:/root/.cache

  # 容器内文件归宿主机用户所有（不是 root）
  docker_run_as_host_user: true

  # 持久化跨会话状态
  container_persistent: true

  # 容器资源配置
  container_cpu: 2
  container_memory: 8192
  container_disk: 102400

  # 容器镜像
  docker_image: nikolaik/python-nodejs:python3.11-nodejs20
```

---

## 宿主机文件权限

Docker 容器默认以 root 运行。在 bind-mount 目录里创建的文件在宿主机上归 root 所有。

**解决**：

```yaml
docker_run_as_host_user: true
```

这会加 `--user <uid>:<gid>` 让容器进程以你的用户身份运行。注意事项：
- 容器内 `/etc/passwd` 没有你的用户条目是正常的，不影响文件读写
- 部分镜像的 entrypoint 期望以 root 启动然后内部降权（如 gosu），开了此选项可能冲突
- 有 `--user` 时 SETUID/SETGID capability 被自动移除

---

## 挂载冲突规则

当一个路径在多个途径都被尝试挂载时：

1. `docker_volumes` 中任何以 `:/workspace` 结尾的条目 → **阻止** 机制 A 和 B 挂载 `/workspace`
2. 机制 A（`docker_mount_cwd_to_workspace`）只挂 `/workspace`，机制 B 挂 `/workspace` 和 `/root`
3. `:/root` 开头的条目在 `docker_volumes` 中同理会覆盖机制 B 的 `/root`

---

## Gateway vs CLI 模式对照

| | CLI (`hermes`) | Gateway (`hermes gateway`) |
|---|---|---|
| cwd 默认值 | `os.getcwd()`（进程当前目录） | `terminal.cwd` 配置值或 `Path.home()` |
| 如何覆盖 | 在项目目录跑 `hermes` | 在 `config.yaml` 里显式写 `cwd` |
| `docker_mount_cwd_to_workspace` | 挂进程 cwd | 挂 `terminal.cwd` 值 |
| `.env` cwd 变量 | `TERMINAL_CWD`（但 config.yaml 优先） | 同，但 `MESSAGING_CWD` 已废弃 |

**要点**：Gateway + Docker backend 下，`terminal.cwd` 是唯一权威的 cwd 来源。别依赖在哪个目录启动 gateway 进程。
