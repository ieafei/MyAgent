"""每轮发现用户级和项目级技能，只解析 SKILL.md 的头部。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SKILLS_DIR_NAME = "skills"
SKILL_FILE_NAME = "SKILL.md"


@dataclass(frozen=True, slots=True)
class Skill:
    """模型只看到名称和简介，真实路径留给 view_skill。"""

    name: str
    description: str
    markdown_path: Path


def discover_skills(workspace_root: Path) -> tuple[Skill, ...]:
    """项目级技能覆盖同名用户级技能，未声明名称时使用目录名。"""
    skills_by_name: dict[str, Skill] = {}
    for root in (Path.home(), workspace_root.resolve()):
        skills_root = root / ".agentlab" / SKILLS_DIR_NAME
        if not skills_root.is_dir() or skills_root.resolve() != skills_root:
            continue
        try:
            skill_directories = sorted(skills_root.iterdir())
        except OSError as error:
            log.warning("[skills] 跳过 %s：%s", skills_root, error)
            continue
        for skill_directory in skill_directories:
            markdown_path = skill_directory / SKILL_FILE_NAME
            if not markdown_path.is_file() or markdown_path.resolve() != markdown_path:
                continue
            try:
                frontmatter = _read_frontmatter(markdown_path)
            except OSError as error:
                log.warning("[skills] 跳过 %s：%s", markdown_path, error)
                continue
            description = frontmatter.get("description")
            if not description:
                log.warning("[skills] 跳过 %s：缺 description 或头部未闭合", markdown_path)
                continue
            skill_name = frontmatter.get("name") or skill_directory.name
            skills_by_name[skill_name] = Skill(skill_name, description, markdown_path)
    return tuple(skills_by_name.values())


def _read_frontmatter(markdown_path: Path) -> dict[str, str]:
    """只支持两个单行标量。读到第二个 --- 就停，不加载正文。"""
    fields: dict[str, str] = {}
    with markdown_path.open(encoding="utf-8", errors="replace") as document:
        if document.readline().strip() != "---":
            return {}
        for header_line in document:
            if header_line.strip() == "---":
                return fields
            key, _, value = header_line.partition(":")
            if key.strip() in {"name", "description"}:
                fields[key.strip()] = value.strip().strip("'\"").strip()
    return {}


__all__ = ["Skill", "SKILLS_DIR_NAME", "discover_skills"]
