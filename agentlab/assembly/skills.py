"""技能（skills）的发现与目录格式化（对齐 codex 的 skills 语义）。

技能 = 一个目录，里面一份 `SKILL.md`：YAML frontmatter（`name` / `description`）+
Markdown 正文。和 codex 一样用「三级披露」：

1. 名称 + 简介 —— 启动时读进系统提示词（目录），供模型判断哪个技能适用；
2. SKILL.md 正文 —— 模型决定用哪个后，用 `read_file` 读（技能在工作区内，读得到，
   不需要特殊注入机制）；
3. references / scripts 等 —— 正文里自己提到、按需读（第一版不做特殊处理）。

目录位置分两级，合并成一张清单（同名技能项目级覆盖用户级）：

- 项目级 `<工作区>/.agentlab/skills/<技能名>/SKILL.md`：正文按需读（沙箱能读到）；
- 用户级 `~/.agentlab/skills/<技能名>/SKILL.md`：home 在 read_file 沙箱之外，正文
  发现时直接注入 system prompt（inject_body）——所以全局技能应当少而精。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SKILLS_DIR_NAME = "skills"
SKILL_FILE_NAME = "SKILL.md"


@dataclass(frozen=True, slots=True)
class Skill:
    """一个已发现的技能：名称、简介、指引的位置或正文。

    - 项目级：`markdown_path` 是相对工作区的路径，给模型 read_file 用，`inject_body` 空；
    - 用户级（~/.agentlab/skills）：home 在 read_file 沙箱之外，正文发现时直接放进
      `inject_body`（进 system prompt），`markdown_path` 只是给人看的绝对路径。
    """

    name: str
    description: str
    markdown_path: Path
    inject_body: str = ""


def load_skills(workspace_root: Path) -> tuple[Skill, ...]:
    """扫两级技能目录，合并成一张清单（同名技能项目级覆盖用户级）。

    用户级先扫、项目级后扫，后扫的写进同一张 dict 的同名键——覆盖就此成立。
    坏技能（缺 SKILL.md / 缺 description / frontmatter 没包好）只记警告、跳过——
    一个技能写坏不该让 agent 起不来。`name` 缺省时用目录名。
    """
    skills_by_name: dict[str, Skill] = {}
    for skills_directory, is_global in (
        (Path.home() / ".agentlab" / SKILLS_DIR_NAME, True),
        (workspace_root / ".agentlab" / SKILLS_DIR_NAME, False),
    ):
        for skill in _scan_skills_directory(skills_directory, workspace_root, is_global=is_global):
            skills_by_name[skill.name] = skill
    return tuple(skills_by_name.values())


def _scan_skills_directory(
    skills_directory: Path, workspace_root: Path, *, is_global: bool
) -> list[Skill]:
    """扫一个技能目录，返回能用的技能；目录不存在返回空列表。"""
    if not skills_directory.is_dir():
        return []
    skills: list[Skill] = []
    for skill_directory in sorted(skills_directory.iterdir()):
        if not skill_directory.is_dir():
            continue
        markdown_file = skill_directory / SKILL_FILE_NAME
        if not markdown_file.is_file():
            log.warning("[skills] 跳过 %s：没有 SKILL.md", skill_directory)
            continue
        contents = markdown_file.read_text(encoding="utf-8", errors="replace")
        frontmatter_name, description = _parse_frontmatter(contents)
        if not description:
            log.warning("[skills] 跳过 %s：frontmatter 缺 description", markdown_file)
            continue
        skills.append(
            Skill(
                name=frontmatter_name or skill_directory.name,
                description=description,
                markdown_path=(
                    markdown_file if is_global else markdown_file.relative_to(workspace_root)
                ),
                inject_body=_strip_frontmatter(contents) if is_global else "",
            )
        )
    return skills


def format_skills_catalog(skills: tuple[Skill, ...]) -> str:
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


def _parse_frontmatter(contents: str) -> tuple[str | None, str | None]:
    """提取 `---` 包裹的 frontmatter 里的 name 和 description。

    手写迷你解析而不是引 yaml 依赖：agentlab 的技能只要两个单行标量字段，
    为这点引入一个 YAML 库不值。没包好 `---` 就返回 (None, None)，调用方跳过。
    """
    lines = contents.splitlines()
    if not lines or lines[0].strip() != "---":
        return (None, None)
    fields: dict[str, str] = {}
    for frontmatter_line in lines[1:]:
        stripped = frontmatter_line.strip()
        if stripped == "---":
            break
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        fields[key.strip()] = value.strip().strip("'\"").strip()
    return (fields.get("name") or None, fields.get("description") or None)


def _strip_frontmatter(contents: str) -> str:
    """去掉 `---` 包裹的 frontmatter，返回正文；没包好就返回原文。

    全局技能的正文要注入 system prompt，frontmatter 是给发现用的元数据，
    不该占 prompt 的空间（name / description 已经单独列在目录段里）。
    """
    lines = contents.splitlines()
    if not lines or lines[0].strip() != "---":
        return contents.strip()
    for index, frontmatter_line in enumerate(lines[1:], start=1):
        if frontmatter_line.strip() == "---":
            return "\n".join(lines[index + 1 :]).strip()
    return contents.strip()


__all__ = ["Skill", "SKILLS_DIR_NAME", "format_skills_catalog", "load_skills"]
