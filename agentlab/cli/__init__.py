"""终端客户端入口。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），拆成子包后这里只剩"入口"：参数解析、
日志、`.env`，把参数交给装配层（`assembly`）和 `repl` / `render` 两个界面子模块。
真正的活儿不在这个文件里。

它自己不当会话，也不当 agent。状态按寿命分三层（goal-and-design 4.14），本文件只活在
**进程层**：读一行、把任务交给一次 run、把结果画出来。会话内容归 `storage.session`，
run 的状态归每次新建的 `Agent`，两者都不在这里驻留。

**不做的事**：不路由、不鉴权、不做 Web。本地单用户，一个进程一个 REPL（goal-and-design 1.4）。
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from dotenv import load_dotenv
from rich.console import Console

from ..assembly.assemble import SYSTEM_PROMPT, _load_project_instructions, _Options
from ..assembly.memory import format_memory_section, load_memory
from ..assembly.skills import format_skills_catalog, load_skills
from ..storage import SessionStore
from ..tools.sandbox import SandboxMode
from .render import _print_policy_check, _print_session_stats, _print_sessions, _print_stats
from .repl import _clean_input, _interactive_loop, _resolve_session, _run


def main(argv: Sequence[str] | None = None) -> int:
    """console script 的入口：`agentlab` 或 `agentlab "一条任务"`。

    同步函数：参数解析、日志、`.env` 都是"进程级"的事，不需要事件循环参与。
    """
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",  # 日志行自己带 [loop]/[think] 前缀，不必再叠一层格式
    )

    console = Console()
    # 不改进程 cwd：用户在哪个目录敲命令，和 agent 被授权动哪个目录，是两件事。
    root = Path(args.root).expanduser().resolve()
    # 凭据两级（见 _load_env_files）：项目级 <root>/.env 优先，用户级 ~/.agentlab/.env 兜底。
    # 加载是入口的职责，库不该改调用方的环境（见 OpenAIClient.from_env 的注释）。
    _load_env_files(root)
    # 系统提示词分两层：通用规则（写死，所有项目一致）+ 项目级指令（AGENTS.md 动态读）。
    # 即使 --system 覆盖了通用规则，项目指令也照样追加——它描述的是"这个项目怎么干活"。
    base_system = args.system or SYSTEM_PROMPT.format(root=root)
    # 系统提示词分三层拼起来：通用规则（写死）+ 项目指令（AGENTS.md）+ 技能目录（skills）。
    # 即使 --system 覆盖了通用规则，后两层也照样追加——它们描述的是"这个项目怎么干活"。
    system_sections = [base_system]
    project_instructions = _load_project_instructions(root)
    if project_instructions:
        system_sections.append(project_instructions)
    skills_catalog = format_skills_catalog(load_skills(root))
    if skills_catalog:
        system_sections.append(skills_catalog)
    # 第四段：跨会话记忆（memory）。空记忆也注入机制说明——模型得先知道有
    # save_memory 工具才会开始积累（见 memory.py 的模块 docstring）。
    system_sections.append(format_memory_section(load_memory()))
    # argparse 的 choices 已把 args.sandbox 限制在三个合法值里，cast 只是告诉类型检查器。
    sandbox_mode = cast(SandboxMode, args.sandbox)
    options = _Options(
        root=root,
        system="\n\n".join(system_sections),
        max_steps=args.max_steps,
        model=args.model,
        sandbox_mode=sandbox_mode,
    )

    if not options.root.is_dir():
        console.print(f"[red]工作区不存在或不是目录[/]：{options.root}")
        return 2

    store = SessionStore()
    # `--list-sessions` 在开会话之前处理：它只是"看看有哪些"，看完就退出，不该顺手
    # 新建一个空会话文件（新会话要等第一轮 save 才落盘，但没必要连对象都造）。
    if args.list_sessions:
        _print_sessions(console, store)
        return 0
    # `--stats` 同理，且它连会话都不需要：用量按运行记，不按进程记。
    # 带 `--session` 时只统计那个会话——用量里 session_id 是一列，不是文件。
    if args.stats:
        if args.session:
            _print_session_stats(console, args.session)
        else:
            _print_stats(console)
        return 0
    # `--check-policy` 同样是"看一眼就退出"：写规则时自测，不进入 REPL。
    if args.check_policy is not None:
        _print_policy_check(console, args.check_policy)
        return 0

    # 单发模式不打印"会话 xxx"这一行：那次跑完就结束，id 对用户没用；接了历史还是要说一声。
    resolved_session = _resolve_session(
        console,
        store,
        resume=args.resume,
        session_id=args.session,
        announce_new=not args.prompt,
    )
    if resolved_session is None:
        return 2
    session, notice = resolved_session

    try:
        if args.prompt:
            # 单发模式也是一次 run：同样给一个会话对象，形状与 REPL 里一致，
            # 落盘也走同一条路——否则"短任务"和"长任务"就成了两套历史语义。
            if notice:
                console.print(f"[dim]{notice}[/]")
            _run(console, options, _clean_input(args.prompt), session, store)
            return 0
        # 这条说明交给 REPL 打：它得排在欢迎横幅之后，否则屏幕上第一行是个
        # 还没解释过的会话 id。
        _interactive_loop(console, options, store, session, notice)
    except KeyboardInterrupt:
        # 只在等输入时才会走到这里（跑任务时的 Ctrl-C 由 _run 内部处理）。
        console.print()
    return 0


def _load_env_files(root: Path) -> None:
    """两级 .env：先项目级（<root>/.env），再用户级（~/.agentlab/.env）。

    load_dotenv 默认不覆盖已存在的变量，所以先读的项目级优先——某项目专用的
    model / base_url 写在项目里，API key 放用户级兜底，任何目录启动都读得到。
    文件不存在时 load_dotenv 静默跳过，不用先判存在。
    """
    load_dotenv(root / ".env")
    load_dotenv(Path.home() / ".agentlab" / ".env")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agentlab",
        description="本地 agent：给它一句话，它自己看文件、改东西。",
    )
    parser.add_argument("prompt", nargs="?", help="一条任务；不给就进交互模式")
    parser.add_argument(
        "--resume", action="store_true", help="接着最近一个会话聊（--list-sessions 查看历史会话）"
    )
    parser.add_argument(
        "-l",
        "--list-sessions",
        action="store_true",
        help="列出已有会话就退出（不进 REPL；id 供 --session 使用）",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="打印运行用量汇总（次数 / 步数 / token / 缓存命中率）就退出；带 --session 只看该会话",
    )
    parser.add_argument(
        "--check-policy",
        metavar="COMMAND",
        default=None,
        help="离线看一条命令会被怎么判（allow / prompt / forbidden），打印后退出",
    )
    parser.add_argument(
        "--session",
        default=None,
        metavar="ID",
        help="用这个 id 的会话：已存在就接上，不存在就以该 id 开一个（可与 --resume 二选一）",
    )
    parser.add_argument(
        "-C", "--root", default=".", help="工作区根目录，文件工具越界即拒（默认当前目录）"
    )
    parser.add_argument("--system", default=None, help="自定义 system prompt（覆盖默认）")
    parser.add_argument(
        "--sandbox",
        choices=["read-only", "workspace-write", "danger-full-access"],
        default="workspace-write",
        help="shell 命令的沙箱模式：workspace-write=工作区可写其余只读（默认）、"
        "read-only=全只读、danger-full-access=不套沙箱裸跑",
    )
    parser.add_argument("--max-steps", type=int, default=10, help="单任务最多几轮（默认 10）")
    parser.add_argument("--model", default=None, help="覆盖 AGENTLAB_MODEL")
    parser.add_argument("-v", "--verbose", action="store_true", help="把 [loop]/[think] 日志打出来")
    args = parser.parse_args(argv)
    if args.resume and args.session:
        # 一个说"接最近的"、一个说"用这个 id"，同时给就是没说清要哪个。
        # 用 parser.error 而不是自己 print：argparse 会顺带打一行用法，退出码也统一是 2。
        parser.error("--resume 与 --session 不能同时使用")
    if args.list_sessions and (args.prompt or args.resume or args.session):
        # 两件事：列会话、干活。同时给时"列完还干不干"没有直观答案，直接拒掉。
        parser.error("--list-sessions 只负责列会话，不能和任务 / --resume / --session 一起用")
    if args.stats and (args.prompt or args.resume or args.list_sessions):
        # `--stats` 是"看一眼用量"，看完没有下文。允许带任务的话，用户就得猜
        # "是记完这一笔再打，还是先打旧的"——两种都能解释，所以不做这个猜测。
        # `--session` 例外：它的意思很明确，就是"只统计这个会话"。
        parser.error("--stats 不能和任务 / --resume / --list-sessions 一起用（可以配 --session）")
    return args


__all__ = ["main"]
