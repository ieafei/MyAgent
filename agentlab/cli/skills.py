"""技能（skills）的发现与目录格式化（对齐 codex 的 skills 语义）。

技能 = 一个目录，里面一份 `SKILL.md`：YAML frontmatter（`name` / `description`）+
Markdown 正文。和 codex 一样用「三级披露」：

1. 名称 + 简介 —— 启动时读进系统提示词（目录），供模型判断哪个技能适用；
2. SKILL.md 正文 —— 模型决定用哪个后，用 `read_file` 读（技能在工作区内，读得到，
   不需要特殊注入机制）；
3. references / scripts 等 —— 正文里自己提到、按需读（第一版不做特殊处理）。

目录位置：`<工作区>/.agentlab/skills/<技能名>/SKILL.md`（项目级；用户级留待以后）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("agentlab.cli")

SKILLS_DIR_NAME = "skills"
SKILL_FILE_NAME = "SKILL.md"


@dataclass(frozen=True, slots=True)
class Skill:
    """一个已发现的技能：名称、简介、SKILL.md 的位置（相对工作区，给模型 read_file 用）。"""

    name: str
    description: str
    markdown_path: Path


def load_skills(workspace_root: Path) -> tuple[Skill, ...]:
    """扫 `<workspace>/.agentlab/skills/<名字>/SKILL.md`，解析 frontmatter，返回能用的技能。

    坏技能（缺 SKILL.md / 缺 description / frontmatter 没包好）只记警告、跳过——
    一个技能写坏不该让 agent 起不来。`name` 缺省时用目录名。
    """
    skills_root = workspace_root / ".agentlab" / SKILLS_DIR_NAME
    if not skills_root.is_dir():
        return ()
    skills: list[Skill] = []
    for skill_dir in sorted(skills_root.iterdir()):
        if not skill_dir.is_dir():
            continue
        markdown_file = skill_dir / SKILL_FILE_NAME
        if not markdown_file.is_file():
            log.warning("[skills] 跳过 %s：没有 SKILL.md", skill_dir)
            continue
        contents = markdown_file.read_text(encoding="utf-8", errors="replace")
        frontmatter_name, description = _parse_frontmatter(contents)
        if not description:
            log.warning("[skills] 跳过 %s：frontmatter 缺 description", markdown_file)
            continue
        skills.append(
            Skill(
                name=frontmatter_name or skill_dir.name,
                description=description,
                markdown_path=markdown_file.relative_to(workspace_root),
            )
        )
    return tuple(skills)


def format_skills_catalog(skills: tuple[Skill, ...]) -> str:
    """把技能清单拼成系统提示词的一段：名称 + 简介 + 正文路径。空清单返回空串。"""
    if not skills:
        return ""
    lines = [
        "## 可用技能（skills）",
        "",
        "工作区在 .agentlab/skills/ 下提供了一些技能，每个是一个目录、内含 SKILL.md。",
        "先按名称和简介判断哪个技能适用；决定用哪个后，先 read_file 它的 SKILL.md 读完整指引，再照着做。",
        "",
    ]
    for skill in skills:
        lines.append(f"- {skill.name}：{skill.description}（正文在 {skill.markdown_path.as_posix()}）")
    return "\n".join(lines)


def _parse_frontmatter(contents: str) -> tuple[str | None, str | None]:
    """提取 `---` 包裹的 frontmatter 里的 name 和 description。

    手写迷你解析而不是引 yaml 依赖：agentlab 的技能只要两个单行标量字段，
    为这点引入一个 YAML 库不值。没包好 `---` 就返回 (None, None)，调用方跳过。
    """
    lines = contents.splitlines()
    if not lines or lines[0].strip() != "---":
        return (None, None)
    fields: dict[str, str] = {}
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        fields[key.strip()] = value.strip().strip("'\"").strip()
    return (fields.get("name") or None, fields.get("description") or None)


__all__ = ["Skill", "SKILLS_DIR_NAME", "format_skills_catalog", "load_skills"]
