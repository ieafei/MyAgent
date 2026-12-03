"""命令审批策略：判一条命令该放行、拒绝、还是问人。

两个来源、两层优先级：

1. 内置危险命令（正则，写死）——永远拒，不能被用户规则覆盖；
2. 用户规则文件（前缀匹配）——`allow` / `ask` / `forbid`，最长前缀优先。

其余默认「问人」。它只管「判」，不执行命令、不做审批交互——那些在 shell.py。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

log = logging.getLogger("agentlab.tools")

DEFAULT_POLICY_PATH = Path.home() / ".agentlab" / "command_policy.rules"
"""默认规则文件。~/.agentlab 已用来放会话和用量，规则也归这里。"""

Decision = Literal["allow", "ask", "forbid"]

# 内置危险命令：只收"问都不必问"的几条，命中即拒、不进入审批。
# 用正则而不是前缀：`curl ... | sh`、`dd of=/dev/sd*` 这类没法用"开头几个词"表达。
# 顺序无关，但每条都要窄到不会挡住正常命令（例如 `rm -rf build/` 必须能过）。
_BUILT_IN_FORBIDDEN: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:^|[;&|]\s*)sudo(?:\s|$)"),
        "sudo 会提权，超出本 agent 的授权范围",
    ),
    (
        re.compile(r"\brm\b[^;&|]*-[A-Za-z]*r[^;&|]*\s+/(?:\s|$|\*)"),
        "递归删除根目录",
    ),
    (
        re.compile(r"\bmkfs(?:\.\w+)?\b"),
        "格式化文件系统",
    ),
    (
        re.compile(r"\bdd\b[^;&|]*\bof=/dev/(?:sd|nvme|hd)"),
        "直接写块设备",
    ),
    (
        re.compile(r"\b(?:curl|wget)\b[^|]*\|\s*(?:ba)?sh\b"),
        "下载内容后直接交给 shell 执行",
    ),
    (
        re.compile(r"\bchmod\b[^;&|]*-R[^;&|]*\b777\b[^;&|]*\s+/(?:\s|$)"),
        "把根目录递归改成 777",
    ),
)


@dataclass(frozen=True, slots=True)
class CommandRule:
    """一条用户规则：命令开头的几个词等于 `prefix` 时，按 `decision` 处置。"""

    decision: Decision
    prefix: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    """已加载的策略：内置危险正则 + 用户规则集。`rules` 为空 = 没有 allow/forbid。"""

    rules: tuple[CommandRule, ...] = ()

    @classmethod
    def load(cls, path: Path = DEFAULT_POLICY_PATH) -> CommandPolicy:
        """读用户规则文件。文件不存在就返回空规则（等价于全部默认问）。

        每行一条：`allow|ask|forbid <命令前缀...>`；`#` 开头是注释。坏行只记警告、
        不抛异常——规则文件是给人随手改的，一处笔误不该让 agent 起不来。
        """
        if not path.is_file():
            return cls()
        parsed_rules: list[CommandRule] = []
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line_number, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            decision = _parse_decision(fields[0])
            prefix = tuple(fields[1:])
            if decision is None or not prefix:
                log.warning(
                    "[command_policy] 跳过第 %d 行（应为 allow/ask/forbid + 命令前缀）：%s",
                    line_number,
                    raw,
                )
                continue
            parsed_rules.append(CommandRule(decision=decision, prefix=prefix))
        return cls(rules=tuple(parsed_rules))

    def forbidden_reason(self, command: str) -> str | None:
        """内置危险命令命中就返回原因，否则 None。永远拒，不能被用户规则覆盖。"""
        for pattern, reason in _BUILT_IN_FORBIDDEN:
            if pattern.search(command):
                return reason
        return None

    def decide(self, command: str) -> Decision:
        """按用户规则判一条命令：allow / ask / forbid。最长前缀匹配，无命中 ask。"""
        tokens = tuple(command.split())
        best_match: CommandRule | None = None
        for rule in self.rules:
            if tokens[: len(rule.prefix)] == rule.prefix:
                if best_match is None or len(rule.prefix) > len(best_match.prefix):
                    best_match = rule
        return best_match.decision if best_match is not None else "ask"


def _parse_decision(value: str) -> Decision | None:
    """把规则文件的第一列翻译成决策；不认识的词返回 None。"""
    if value == "allow":
        return "allow"
    if value == "ask":
        return "ask"
    if value == "forbid":
        return "forbid"
    return None


__all__ = [
    "CommandPolicy",
    "CommandRule",
    "DEFAULT_POLICY_PATH",
    "Decision",
]
