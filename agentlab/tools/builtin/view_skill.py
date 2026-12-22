"""按目录中的技能名读取指引，不扩大通用文件工具的工作区。"""

from collections.abc import Mapping
from pathlib import Path

from ..base import Tool, ToolResult


class ViewSkill(Tool):
    name = "view_skill"
    can_run_in_parallel = True
    # 正文照常返回给模型。用户级技能可能属于其他项目，避免在当前工作区额外存一份。
    archive_output = False
    description = "按技能名读取 SKILL.md。指引引用的资料可用同一技能名和 reference 另读。"
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "可用技能目录中的名称"},
            "reference": {"type": "string", "description": "如 references/checklist.md"},
        },
        "required": ["name"],
        "additionalProperties": False,
    }

    def __init__(self, paths_by_name: Mapping[str, Path]) -> None:
        self._paths_by_name = paths_by_name

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        name = str(tool_arguments["name"])
        document = self._paths_by_name.get(name)
        if document is None:
            return ToolResult.fail(f"未发现技能 {name!r}，请核对可用技能目录。")

        if "reference" in tool_arguments:
            relative_path = Path(str(tool_arguments["reference"]))
            if not relative_path.is_relative_to("references") or ".." in relative_path.parts:
                return ToolResult.fail("只能读取所选技能 references/ 下的相对路径。")
            document = document.parent / relative_path

        try:
            if document.resolve() != document or not document.is_file():
                return ToolResult.fail("技能文件不存在或路径包含符号链接。")
            return ToolResult.success(document.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError):
            return ToolResult.fail("无法读取技能文件，请检查路径、权限和 UTF-8 编码。")
