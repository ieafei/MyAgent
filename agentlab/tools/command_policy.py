"""命令审批策略：判一条命令该放行、拒绝、还是问人（对齐 codex execpolicy 的语义）。

两个来源、两层优先级：

1. 内置危险命令（正则，写死）——永远拒，不能被用户规则覆盖；
2. 用户规则文件（前缀匹配）——`allow` / `prompt` / `forbidden`，多规则命中取最严格。

其余默认「问人」。它只管「判」，不执行命令、不做审批交互——那些在 shell.py。

规则文件格式（`~/.agentlab/command_policy.rules`）：

    decision 前缀token... [@ 原因]

- `decision` 取 `allow` / `prompt` / `forbidden`；
- 前缀按 token 匹配：命令开头的词和前缀完全相等即命中；
- `@` 之后是 `justification`（原因），会显示给用户/模型；
- 缩进的 `? 命令` / `! 命令` 行是这条规则的**自检**：`?` 表示必须命中、`!` 表示
  必须不命中，加载时验证，不符就抛错（规则作者的笔误该在启动时暴露）。

例：

    allow git status
    prompt git push
    forbidden rm -rf @ 递归删除太危险，用 git rm 或移到临时目录
      ? rm -rf /tmp
      ! rm build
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

Decision = Literal["allow", "prompt", "forbidden"]

# 决策的严格度：多规则命中时取最严格者（codex 语义），forbidden 最重。
_DECISION_SEVERITY: dict[Decision, int] = {"allow": 0, "prompt": 1, "forbidden": 2}

# 内置危险命令：只收"问都不必问"的几条，命中即拒、不进入审批。
# 用正则而不是前缀：`curl ... | sh`、`dd of=/dev/sd*` 这类没法用"开头几个词"表达。
_BUILT_IN_FORBIDDEN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|[;&|]\s*)sudo(?:\s|$)"), "sudo 会提权，超出本 agent 的授权范围"),
    (re.compile(r"\brm\b[^;&|]*-[A-Za-z]*r[^;&|]*\s+/(?:\s|$|\*)"), "递归删除根目录"),
    (re.compile(r"\bmkfs(?:\.\w+)?\b"), "格式化文件系统"),
    (re.compile(r"\bdd\b[^;&|]*\bof=/dev/(?:sd|nvme|hd)"), "直接写块设备"),
    (re.compile(r"\b(?:curl|wget)\b[^|]*\|\s*(?:ba)?sh\b"), "下载内容后直接交给 shell 执行"),
    (re.compile(r"\bchmod\b[^;&|]*-R[^;&|]*\b777\b[^;&|]*\s+/(?:\s|$)"), "把根目录递归改成 777"),
)


@dataclass(frozen=True, slots=True)
class CommandRule:
    """一条用户规则：命令开头的 token 等于 `prefix` 时，按 `decision` 处置。"""

    decision: Decision
    prefix: tuple[str, ...]
    justification: str = ""


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    """已加载的策略：内置危险正则 + 用户规则集。`rules` 为空 = 没有 allow/prompt/forbid。"""

    rules: tuple[CommandRule, ...] = ()

    @classmethod
    def load_policy(cls, path: Path = DEFAULT_POLICY_PATH) -> CommandPolicy:
        """读规则文件。文件不存在就返回空规则（等价于全部默认问）。

        坏行（decision 不认识、缺前缀）只记警告、跳过；但**自检不符**（`?` 示例没命中、
        `!` 示例误命中）会抛 `ValueError`——那是规则作者的笔误，该在加载时就暴露，
        而不是等 agent 真跑一条危险命令才发现规则是坏的。
        """
        if not path.is_file():
            return cls()

        parsed_rules: list[CommandRule] = []
        current_rule: CommandRule | None = None
        current_rule_line = 0
        match_examples: list[str] = []
        not_match_examples: list[str] = []

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line_number, original_line in enumerate(lines, start=1):
            rule_text = original_line.strip()
            if not rule_text or rule_text.startswith("#"):
                continue

            if original_line[:1] in (" ", "\t"):
                # 缩进行 = 上一条规则的自检（? / !）。
                if rule_text.startswith("?"):
                    match_examples.append(rule_text[1:].strip())
                elif rule_text.startswith("!"):
                    not_match_examples.append(rule_text[1:].strip())
                else:
                    log.warning(
                        "[command_policy] 跳过第 %d 行（缩进行应为 ? 或 ! 开头）：%s",
                        line_number,
                        original_line,
                    )
                continue

            # 非缩进 = 新规则。先把上一条规则（连同自检）校验并提交。
            if current_rule is not None:
                _validate_self_tests(
                    current_rule, match_examples, not_match_examples, current_rule_line
                )
                parsed_rules.append(current_rule)

            current_rule = _parse_rule_line(rule_text, line_number)
            current_rule_line = line_number
            match_examples = []
            not_match_examples = []

        if current_rule is not None:
            _validate_self_tests(
                current_rule, match_examples, not_match_examples, current_rule_line
            )
            parsed_rules.append(current_rule)

        return cls(rules=tuple(parsed_rules))

    def evaluate_command(self, command: str) -> tuple[Decision, str]:
        """判一条命令，返回 (决策, 原因)。forbidden 时原因非空，allow/prompt 恒为空。

        先判内置危险正则（永远拒），再按用户规则取最严格者，无命中则 `prompt`（问人）。
        """
        for pattern, reason in _BUILT_IN_FORBIDDEN:
            if pattern.search(command):
                return ("forbidden", reason)

        command_tokens = tuple(command.split())
        strictest_rule: CommandRule | None = None
        for rule in self.rules:
            if _has_command_prefix(command_tokens, rule.prefix):
                if (
                    strictest_rule is None
                    or _DECISION_SEVERITY[rule.decision]
                    > _DECISION_SEVERITY[strictest_rule.decision]
                ):
                    strictest_rule = rule

        if strictest_rule is None:
            return ("prompt", "")
        return (strictest_rule.decision, strictest_rule.justification)


def _parse_rule_line(rule_text: str, line_number: int) -> CommandRule | None:
    """把一行规则解析成 CommandRule；格式不对返回 None（调用方记警告跳过）。"""
    words = rule_text.split()
    decision = _parse_decision(words[0])
    rest_of_line = words[1:]
    if "@" in rest_of_line:
        at_index = rest_of_line.index("@")
        prefix = tuple(rest_of_line[:at_index])
        justification = " ".join(rest_of_line[at_index + 1 :])
    else:
        prefix = tuple(rest_of_line)
        justification = ""
    if decision is None or not prefix:
        log.warning(
            "[command_policy] 跳过第 %d 行（应为 allow/prompt/forbidden + 命令前缀）：%s",
            line_number,
            rule_text,
        )
        return None
    return CommandRule(decision=decision, prefix=prefix, justification=justification)


def _parse_decision(value: str) -> Decision | None:
    """把规则文件的第一列翻译成决策；不认识的词返回 None。"""
    if value == "allow":
        return "allow"
    if value == "prompt":
        return "prompt"
    if value == "forbidden":
        return "forbidden"
    return None


def _has_command_prefix(command_tokens: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    """命令开头这几个词和前缀完全相等，就算命中。"""
    return command_tokens[: len(prefix)] == prefix


def _validate_self_tests(
    rule: CommandRule,
    match_examples: list[str],
    not_match_examples: list[str],
    rule_line: int,
) -> None:
    """校验一条规则的自检示例：? 必须命中、! 必须不命中，不符抛 ValueError。"""
    for example in match_examples:
        if not _has_command_prefix(tuple(example.split()), rule.prefix):
            raise ValueError(
                f"command_policy 第 {rule_line} 行规则的自检失败："
                f"? 示例「{example}」没有命中前缀 {rule.prefix}"
            )
    for example in not_match_examples:
        if _has_command_prefix(tuple(example.split()), rule.prefix):
            raise ValueError(
                f"command_policy 第 {rule_line} 行规则的自检失败："
                f"! 示例「{example}」不该命中前缀 {rule.prefix}"
            )


__all__ = [
    "CommandPolicy",
    "CommandRule",
    "DEFAULT_POLICY_PATH",
    "Decision",
]
