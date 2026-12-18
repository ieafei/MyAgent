"""将全量保存跨会话记忆的能力暴露给模型。"""

from __future__ import annotations

from collections.abc import Mapping

from ...storage.memory_store import MEMORY_FILE_PATH_DISPLAY, MEMORY_MAX_CHARS, save_memory
from ..base import Tool, ToolResult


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

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        try:
            saved_chars = save_memory(str(tool_arguments["content"]))
        except ValueError as caught_error:
            return ToolResult.fail(str(caught_error))
        return ToolResult.success(f"已保存记忆（{saved_chars} 字符）。下次对话开始时会自动读入。")


__all__ = ["SaveMemory"]
