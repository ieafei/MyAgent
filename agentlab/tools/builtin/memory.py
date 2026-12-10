"""跨会话记忆的写路径：`SaveMemory` 工具 + 记忆文件的存储坐标。

读路径（`load_memory` / `format_memory_section`）在 `cli/memory.py`——那是装配期
资源，跟着装配层走；这里的写路径是运行时工具，跟 fetch / fs / shell 一个待遇。

设计见 goal-and-design 4.16，两个关键决策：

- **覆盖式**：content 是"更新后的完整记忆"。合并新旧条目需要判断语义，模型做得了
  （现有记忆就在它的上下文里），工具做不了——工具只负责"存你给的文本"和"守住
  大小上限"两件机械的事。
- **注入与写入共用同一上限** `MEMORY_MAX_CHARS`：文件超限时 save_memory 拒绝并
  提示精简。两个上限一致，保证"模型上下文里的记忆 = 文件全量"，覆盖写才不会
  丢掉它没看到的尾部。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..base import Tool, ToolResult

MEMORY_DIR = Path.home() / ".agentlab" / "memories"
"""记忆目录（跟人走，跨项目生效，见 goal-and-design 4.15）。"""

MEMORY_FILE = MEMORY_DIR / "MEMORY.md"

MEMORY_MAX_CHARS = 8_000
"""记忆文件的总字符上限，约 2k token。

注入与写入共用同一上限（见模块 docstring）：文件超限时 save_memory 拒绝，模型必须
合并旧条目、精简后再写。这保证"模型上下文里的记忆 = 文件全量"，覆盖式写入才安全。
"""

MEMORY_FILE_PATH_DISPLAY = "~/.agentlab/memories/MEMORY.md"
"""给模型看的"人话路径"：真实路径带用户名（/home/xxx/.agentlab/...），
展示给模型浪费 token 还泄露信息。读路径（cli/memory.py）也用它。"""


class SaveMemory(Tool):
    """写跨会话记忆：把更新后的完整记忆覆盖保存到全局记忆文件。"""

    name = "save_memory"
    description = (
        f"把值得跨会话记住的东西写进全局记忆文件（{MEMORY_FILE_PATH_DISPLAY}），"
        "以后每次对话开始都会自动读入。\n\n"
        "**什么时候写**：了解到用户持久的偏好（代码风格、沟通习惯）、反复强调的事实、"
        "踩过的坑和教训。会话过程的临时细节不值得记。\n"
        "**写法**：content 是更新后的完整记忆内容——把新条目与现有记忆合并后整体给出，"
        "覆盖保存。优先更新已有条目而不是新增；总长不要超过 "
        f"{MEMORY_MAX_CHARS} 字符（约 2k token）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": (
                    "更新后的完整记忆内容（markdown 条目式，合并了新条目与现有记忆）。"
                    "总长上限约 2k token。"
                ),
            },
        },
        "required": ["content"],
    }

    async def run(self, args: Mapping[str, object]) -> ToolResult:
        content = str(args["content"]).strip()
        if not content:
            return ToolResult.fail("记忆内容为空：要么写有内容的记忆，要么别调这个工具。")
        if len(content) > MEMORY_MAX_CHARS:
            return ToolResult.fail(
                f"记忆太长（{len(content)} 字符，上限 {MEMORY_MAX_CHARS}）。"
                "合并或精简条目后重写：优先更新已有条目，删掉不再重要的细节。"
            )
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        MEMORY_FILE.write_text(content + "\n", encoding="utf-8")
        return ToolResult.success(
            f"已保存记忆（{len(content)} 字符）。下次对话开始时会自动读入。"
        )


__all__ = [
    "MEMORY_DIR",
    "MEMORY_FILE",
    "MEMORY_FILE_PATH_DISPLAY",
    "MEMORY_MAX_CHARS",
    "SaveMemory",
]
