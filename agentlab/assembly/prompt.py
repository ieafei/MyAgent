"""系统提示词的两种生命周期。项目指令和技能只加载一次，记忆每轮读取。"""

from pathlib import Path

from ..storage.memory_store import MEMORY_FILE_PATH_DISPLAY, load_memory
from .skills import Skill, load_skills

SYSTEM_PROMPT = """你是运行在用户本机终端里的 agent，工作区根目录是 __ROOT__。

工具分两组：
- 内置：文件（list_files / read_file / grep / write_file / edit_file，路径必须在工作区内）、
  fetch（GET 一个 http/https 地址，返回状态码与正文，只读、无副作用，不需要确认）、
  shell（在工作区根目录执行一条命令——测试、构建、git、格式转换。**按审批规则，
  命令可能直接执行，也可能先展示给用户确认**，所以命令要写完整、能独立读懂）。
- MCP（名字带 `mcp__` 前缀）：来自工作区 `.agentlab/mcp.toml` 里配置的外部服务，
  能力看各自的工具描述。

先看清楚再动手：不确定路径就先 list_files / grep 确认，不要凭猜改文件。
读、写、改文件优先用专用工具——它们有路径约束，报错也更清楚。
改完用一两句话说明改了什么；失败就如实说失败，不要编造结果。
命令被拒绝时不要原样重试，换一种做法或直接问用户。

只做用户要求的事：**不要顺手新建记忆、笔记、TODO 这类文件**，也不要改与任务无关的文件。
真要落盘，先问一句。跨会话记忆（用户偏好、经验教训）走 `save_memory` 工具，不落工作区文件。"""


def render_system_prompt(root: Path) -> str:
    """把模板里的工作区根目录占位符换成真实路径。

    用 `str.replace` 而不是 `str.format`：工作区路径可能含花括号
    （如 `/tmp/{wip}/ws`），format 会把路径里的花括号也当占位符解析，
    撞上就 KeyError。
    """
    return SYSTEM_PROMPT.replace("__ROOT__", str(root))


def _load_project_instructions(root: Path) -> str:
    """读项目级指令，两级合并：

    1. `~/.agentlab/AGENTS.md`——用户级全局（跨项目生效的个人规矩）；
    2. `<root>/AGENTS.md`——项目级；
    3. `<root>/AGENTS.override.md`——项目内的个人覆盖（不进 git）。

    顺序即优先级：后读的排在后面，system prompt 里后文压前文——项目比全局更具体。
    三个都没有就返回空串，调用方不用判 None。
    """
    parts: list[str] = []
    for path in (
        Path.home() / ".agentlab" / "AGENTS.md",
        root / "AGENTS.md",
        root / "AGENTS.override.md",
    ):
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                parts.append(content)
    return "\n\n".join(parts)


def _build_skills_section(skills: tuple[Skill, ...]) -> str:
    """把技能清单拼成系统提示词的一段。空清单返回空串。

    目录段统一列两级技能（名称 + 简介，供模型判断适用性）；项目级给正文路径
    （按需 read_file），全局级把正文直接注入（home 沙箱读不到，见 load_skills）。
    """
    if not skills:
        return ""
    project_skills = [skill for skill in skills if not skill.inject_body]
    global_skills = [skill for skill in skills if skill.inject_body]
    lines = [
        "## 可用技能（skills）",
        "",
        "项目级技能在 .agentlab/skills/ 下，每个是一个目录、内含 SKILL.md。",
        "先按名称和简介判断哪个技能适用；决定用哪个后，先 read_file 它的 SKILL.md "
        "读完整指引，再照着做。",
        "",
    ]
    for skill in project_skills:
        catalog_entry = (
            f"- {skill.name}：{skill.description}（正文在 {skill.markdown_path.as_posix()}）"
        )
        lines.append(catalog_entry)
    for skill in global_skills:
        lines.append(f"- {skill.name}：{skill.description}（全局技能，正文已附在下方）")
    if global_skills:
        lines.append("")
        lines.append("## 全局技能正文（来自 ~/.agentlab/skills，已注入，不需要 read_file）")
        for skill in global_skills:
            lines.append(f"### {skill.name}")
            lines.append(skill.inject_body)
    return "\n".join(lines)


def _build_memory_section() -> str:
    """空记忆也保留使用说明，让模型知道如何保存第一条。"""
    content = load_memory()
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


def build_base_prompt(root: Path, system: str | None = None) -> str:
    """--system 仅覆盖通用规则，用户指令和技能仍然保留。"""
    sections = (
        system or render_system_prompt(root),
        _load_project_instructions(root),
        _build_skills_section(load_skills(root)),
    )
    return "\n\n".join(section for section in sections if section)


def build_system_prompt(base_prompt: str) -> str:
    """每轮重新加载记忆，同一 REPL 里上轮的写入立即可见。"""
    memory_section = _build_memory_section()
    return f"{base_prompt}\n\n{memory_section}" if base_prompt else memory_section
