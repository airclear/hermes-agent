"""deliver_file 内置工具 —— 把文件作为附件交付给用户下载。

工具 handler 在 hermes 宿主进程里运行；通过 ShellFileOperations 走 docker exec
进入 agent 的沙箱容器执行 mv/stat，所以源文件可以在容器里的任何可读路径，
最终落到容器内挂载的 HERMES_DELIVERY_DIR（由 host 通过 docker_env 注入）。
落地后 host 侧通过同名 bind mount 直接看到这个文件。

目标路径结构：``$HERMES_DELIVERY_DIR/<task_id>/<epoch_ms>/<basename>``
    - task_id 由 registry.dispatch 注入（agent-factory 走 api_server platform，
      task_id = session_id or uuid4，恒有值），用于在 host 侧区分不同会话产出的文件；
    - epoch_ms 是 host 当前时间的毫秒时间戳，保证同一会话内多次交付互不覆盖；
    - basename 取 source_path 最后一段。

成功返回的结构（tool_result 序列化后的 JSON）：
    {
      "delivered_path": 容器内的最终逻辑路径,
      "name": 最终文件名（重名时已经自动加 -1/-2 后缀）,
      "size": 字节数,
      "mime": best-effort MIME
    }

历史：早期作为 agent-factory 的外部 entry-point 插件（af-deliver）分发，
依赖 pip 安装 + plugins.enabled 放行，存在"某实例没装/没放行则 deliver_file 消失"
的隐患。现内置到 hermes 源码，随本体发布、免安装，消除该脆弱点。
"""

from __future__ import annotations

import logging
import mimetypes
import shlex
import time
from typing import Any, Dict

from tools.file_tools import _get_file_ops
from tools.registry import registry, tool_error, tool_result

logger = logging.getLogger(__name__)


DELIVERY_DIR_ENV = "HERMES_DELIVERY_DIR"


DELIVER_FILE_SCHEMA: Dict[str, Any] = {
    "name": "deliver_file",
    "description": (
        "把文件作为附件交付给用户下载。"
        "\n\n"
        "**判据：看用户原话有没有明确表达\"要文件\"的意图**，"
        "不要看你内部是不是产生了文件。"
        "用户没说要文件，哪怕你顺手生成了 csv/png/json，也不要调用。"
        "\n\n"
        "应该调用的情况（用户原话里有明确意图）：\n"
        "- \"介绍下你自己，用 txt 文件发给我\"\n"
        "- \"做一份销售报表导出成 Excel\"\n"
        "- \"画个柱状图\" / \"画个图看看\" → 图就是产物本身\n"
        "- \"生成一份 PPT / Word / PDF\"\n"
        "- \"把结果下载下来 / 存成文件 / 打包给我\"\n"
        "\n"
        "不应该调用的情况（用户只想看内容，不要文件）：\n"
        "- \"介绍下你自己\" → 直接文字回答\n"
        "- \"帮我分析这份数据\" → 文字 + 表格回答，即使你算的时候写了中间文件\n"
        "- \"写一段 Python 代码\" → 直接贴代码块\n"
        "- \"返回 JSON 给我\" → 内联返回，不落盘\n"
        "- \"这张图里是什么\" → 用 vision 分析后文字回答，不要把原图再交付一遍\n"
        "\n"
        "拿不准时：默认不调用，先用文字回答；用户后续要求\"发文件\"再调用。"
        "每个要交付的文件调用一次。调用成功后源文件会被移动到交付目录，"
        "host 会自动把文件推送给用户 —— 你不需要在回复里再贴一遍路径或文件名。"
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source_path": {
                "type": "string",
                "description": (
                    "要交付的文件的**绝对路径**（必须以 / 开头）。"
                    "必须是已经存在的普通文件，不能是目录、符号链接或相对路径。"
                    "文件名就用这个路径的 basename，所以在写文件时就起好用户看得懂的名字。"
                ),
            },
            "text_ref_start": {
                "type": "integer",
                "description": (
                    "可选：如果你在回复文本中提到了这个文件（如文件名），"
                    "传入提到位置的起始字符索引（UTF-16 code unit offset）。"
                    "配合 text_ref_end 使用，用于在用户界面中高亮文件引用。"
                    "如果回复里没提到文件，留空即可。"
                ),
            },
            "text_ref_end": {
                "type": "integer",
                "description": (
                    "可选：文件名在回复文本中的结束字符索引（不含，UTF-16 code unit offset）。"
                    "与 text_ref_start 配合使用。"
                ),
            },
        },
        "required": ["source_path"],
    },
}


def _shell_quote(value: str) -> str:
    return shlex.quote(value)


def _guess_mime(name: str) -> str:
    mime, _ = mimetypes.guess_type(name)
    return mime or "application/octet-stream"


def _basename(path: str) -> str:
    cleaned = path.rstrip("/")
    idx = cleaned.rfind("/")
    return cleaned[idx + 1 :] if idx >= 0 else cleaned


def _split_ext(name: str) -> tuple[str, str]:
    idx = name.rfind(".")
    if idx <= 0:
        return name, ""
    return name[:idx], name[idx:]


def _resolve_delivery_dir(file_ops) -> str | None:
    """读容器内的 HERMES_DELIVERY_DIR，未配置返回 None。"""
    result = file_ops._exec(f"printenv {DELIVERY_DIR_ENV} || true")
    value = (result.stdout or "").strip()
    return value or None


def _path_exists(file_ops, path: str) -> bool:
    result = file_ops._exec(f"test -e {_shell_quote(path)}")
    return result.exit_code == 0


def _is_regular_file(file_ops, path: str) -> bool:
    result = file_ops._exec(f"test -f {_shell_quote(path)}")
    return result.exit_code == 0


def _file_size(file_ops, path: str) -> int:
    # wc -c 在 Linux/macOS shell 上都能跑，避免 stat 的 GNU/BSD 参数差异。
    result = file_ops._exec(f"wc -c < {_shell_quote(path)}")
    text = (result.stdout or "").strip()
    try:
        return int(text)
    except ValueError:
        return 0


def _ensure_unique_name(file_ops, directory: str, name: str) -> str:
    """目标文件名重复时在扩展名前追加 -1/-2/... 直到唯一。"""
    candidate = name
    if not _path_exists(file_ops, f"{directory}/{candidate}"):
        return candidate
    stem, ext = _split_ext(name)
    for n in range(1, 1000):
        candidate = f"{stem}-{n}{ext}"
        if not _path_exists(file_ops, f"{directory}/{candidate}"):
            return candidate
    raise RuntimeError(
        f"deliver_file: 无法为 {name} 在 {directory} 下找到不冲突的文件名"
    )


_SESSION_ID_SAFE_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


def _sanitize_session_segment(raw: str) -> str:
    """把 task_id 规范成只含 [A-Za-z0-9._-] 的目录名。

    api_server platform 下 task_id 是 uuid4（含连字符，已在白名单内）或 host
    传入的会话 ID。这里做防御性清洗，避免任意输入污染路径。
    """
    cleaned = "".join(ch for ch in raw if ch in _SESSION_ID_SAFE_CHARS)
    return cleaned or "unknown-session"


def handle_deliver_file(args: Dict[str, Any], **kw: Any) -> str:
    # registry.dispatch 必传 task_id；api_server platform 把 session_id 也写进 task_id。
    # 这里 fallback 到 "default" 仅为兼容直接调 dispatch 的单元测试场景。
    task_id = kw.get("task_id") or "default"
    session_segment = _sanitize_session_segment(task_id)
    epoch_ms = str(int(time.time() * 1000))

    source_path = args.get("source_path")
    if not isinstance(source_path, str) or not source_path.strip():
        return tool_error("deliver_file: source_path 必填，且必须是非空字符串。")
    source_path = source_path.strip()
    if not source_path.startswith("/"):
        return tool_error(
            f"deliver_file: source_path 必须是绝对路径（以 / 开头），收到 {source_path!r}。"
        )

    try:
        file_ops = _get_file_ops(task_id)
    except Exception as exc:
        logger.exception("deliver_file: 获取沙箱 shell 失败 task_id=%s", task_id)
        return tool_error(f"deliver_file: 无法访问沙箱 shell：{exc}")

    delivery_root = _resolve_delivery_dir(file_ops)
    if not delivery_root:
        return tool_error(
            "deliver_file: 沙箱未配置 HERMES_DELIVERY_DIR，host 端必须通过 docker_env 注入该变量。"
        )

    if not _path_exists(file_ops, source_path):
        return tool_error(f"deliver_file: 源文件不存在：{source_path}")
    if not _is_regular_file(file_ops, source_path):
        return tool_error(f"deliver_file: 源路径不是普通文件：{source_path}")

    target_name = _basename(source_path)
    if not target_name:
        return tool_error("deliver_file: 无法从 source_path 推断出文件名。")

    delivery_dir = f"{delivery_root.rstrip('/')}/{session_segment}/{epoch_ms}"
    mkdir = file_ops._exec(f"mkdir -p {_shell_quote(delivery_dir)}")
    if mkdir.exit_code != 0:
        return tool_error(
            f"deliver_file: 创建交付目录 {delivery_dir} 失败："
            f"{(mkdir.stdout or '').strip()}"
        )

    try:
        final_name = _ensure_unique_name(file_ops, delivery_dir, target_name)
    except RuntimeError as exc:
        return tool_error(str(exc))

    dest_path = f"{delivery_dir}/{final_name}"
    move_result = file_ops.move_file(source_path, dest_path)
    if move_result.error:
        return tool_error(f"deliver_file: {move_result.error}")

    size = _file_size(file_ops, dest_path)
    payload: Dict[str, Any] = {
        "delivered_path": dest_path,
        "name": final_name,
        "size": size,
        "mime": _guess_mime(final_name),
    }
    # 可选：模型给出的回复文本中引用位置，透传给 host 用于 annotation
    start = args.get("text_ref_start")
    end = args.get("text_ref_end")
    if isinstance(start, int) and isinstance(end, int) and 0 <= start < end:
        payload["text_ref_start"] = start
        payload["text_ref_end"] = end
    return tool_result(payload)


# 模块顶层注册：被 tools/registry.py 的 discover_builtin_tools() 在启动时自动
# import 并登记（AST 检测到本行的 registry.register(...) 调用即视为自注册工具）。
registry.register(
    name="deliver_file",
    toolset="af-deliver",
    schema=DELIVER_FILE_SCHEMA,
    handler=handle_deliver_file,
    emoji="📦",
)
