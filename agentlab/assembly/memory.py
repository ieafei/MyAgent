"""跨会话记忆的读路径：run 装配时读记忆文件、拼成 system prompt 第四段。

写路径（`SaveMemory` 工具）在 `tools/builtin/memory.py`——那是运行时工具；这里的
读路径是装配期资源，跟 `skills.py` 同构，跟着装配层走。

解决的问题：agent 每轮对话都从零开始，用户的持久偏好与踩过的坑每次都要重讲。
AGENTS.md 是**人**写和维护的，memory 是 **agent 自己**积累的——对话中发现值得
长期记住的事，调 `save_memory` 写下来，之后每次 run 启动时自动注入。

与 codex 完整版的差异（goal-and-design 4.16）：codex 是"会话空闲 12h 后后台提炼
合并"的两阶段流水线，依赖常驻进程；agentlab 每 run 一次短命进程，没有后台，所以
砍掉流水线，只留"模型主动写 + 启动注入"两条路径。
"""

from __future__ import annotations

from ..tools.builtin.memory import MEMORY_FILE, MEMORY_FILE_PATH_DISPLAY


def load_memory() -> str:
    """读全局记忆文件；不存在或为空返回空串。

    与 `_load_project_instructions` 同一个约定：返回空串，调用方不用判 None。
    读损坏的文件用 errors="replace"，一个坏记忆文件不该让 agent 起不来。
    """
    if not MEMORY_FILE.is_file():
        return ""
    return MEMORY_FILE.read_text(encoding="utf-8", errors="replace").strip()


def format_memory_section(content: str) -> str:
    """把记忆拼成 system prompt 的一段。空记忆也返回机制说明。

    空记忆时也要让模型知道 save_memory 工具存在，否则它永远不会开始积累；
    有记忆时先给使用说明再给内容——说明说清"这是你自己写的、怎么更新"，
    防止模型把记忆当成不可改的权威文本。
    """
    lines = [
        "## 跨会话记忆（memory）",
        "",
        "以下是你过去积累的记忆（用户偏好、经验教训），跨会话、跨项目生效。",
        "对话中了解到值得长期记住的事，用 save_memory 工具更新（合并已有条目、保持紧凑）。",
        "",
    ]
    if content:
        lines.append(content)
    else:
        lines.append(f"当前没有已存记忆（文件 {MEMORY_FILE_PATH_DISPLAY} 还不存在或为空）。")
    return "\n".join(lines)


__all__ = [
    "format_memory_section",
    "load_memory",
]
