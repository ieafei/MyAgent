"""终端入口。加载环境变量，分发管理命令、单次任务和交互会话。"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from dotenv import load_dotenv
from rich.console import Console
from rich.markup import escape

from ..assembly.assemble import AgentOptions
from ..assembly.prompt import build_base_prompt
from ..storage import SessionStore
from ..tools.sandbox import SandboxMode
from .arguments import parse_cli_arguments
from .render import (
    _confirm_delete,
    _print_policy_check,
    _print_session_stats,
    _print_sessions,
    _print_stats,
)
from .repl import _clean_user_input, _resolve_session, _run_interactive_loop, _run_session_turn


def main(argv: Sequence[str] | None = None) -> int:
    """供 `agentlab` 和 `python -m agentlab.cli.main` 共用的入口。

    同步函数：参数解析、日志、`.env` 都是"进程级"的事，不需要事件循环参与。
    """
    cli_arguments = parse_cli_arguments(argv)
    logging.basicConfig(
        level=logging.INFO if cli_arguments.verbose else logging.WARNING,
        format="%(message)s",  # 日志行自己带 [loop]/[think] 前缀，不必再叠一层格式
    )

    console = Console()
    # 不改进程 cwd：用户在哪个目录敲命令，和 agent 被授权动哪个目录，是两件事。
    root = Path(cli_arguments.root).expanduser().resolve()
    # 工作区 .env 优先，用户级 ~/.agentlab/.env 兜底。
    # 加载是入口的职责，库不该改调用方的环境（见 OpenAIClient.create_from_environment 的注释）。
    _load_environment_files(root)

    if not root.is_dir():
        console.print(f"[red]工作区不存在或不是目录[/]：{root}")
        return 2

    session_store = SessionStore()
    # `--list-sessions` 在开会话之前处理：它只是"看看有哪些"，看完就退出，不该顺手
    # 新建一个空会话文件（新会话要等第一轮 save 才落盘，但没必要连对象都造）。
    if cli_arguments.list_sessions:
        _print_sessions(console, session_store)
        return 0
    # `--stats` 同理，且它连会话都不需要：用量按运行记，不按进程记。
    # 带 `--session` 时只统计那个会话——用量里 session_id 是一列，不是文件。
    if cli_arguments.stats:
        if cli_arguments.session:
            _print_session_stats(console, cli_arguments.session)
        else:
            _print_stats(console)
        return 0
    # `--check-policy` 同样是"看一眼就退出"：写规则时自测，不进入 REPL。
    if cli_arguments.check_policy is not None:
        _print_policy_check(console, cli_arguments.check_policy)
        return 0
    # 会话管理三兄弟（delete / archive / unarchive）也是"干完就退出"：它们动的是
    # 磁盘上的历史文件，和"接下来开哪个会话"是两码事，所以排在 `_resolve_session` 之前。
    if cli_arguments.session_action is not None:
        action, session_id = cli_arguments.session_action
        return _run_session_action(
            console, session_store, action, session_id, assume_yes=cli_arguments.yes
        )

    # 管理命令已返回，只有实际对话才需要加载项目指令和技能。
    options = AgentOptions(
        root=root,
        base_prompt=build_base_prompt(root, cli_arguments.system),
        max_steps=cli_arguments.max_steps,
        model=cli_arguments.model,
        sandbox_mode=cast(SandboxMode, cli_arguments.sandbox),
    )

    # 单发模式不打印"会话 xxx"这一行：那次跑完就结束，id 对用户没用；接了历史还是要说一声。
    resolved_session = _resolve_session(
        console,
        session_store,
        resume=cli_arguments.resume,
        fork=cli_arguments.fork,
        session_id=cli_arguments.session,
        announce_new=not cli_arguments.prompt,
    )
    if resolved_session is None:
        return 2
    session, notice = resolved_session

    try:
        if cli_arguments.prompt:
            # 单发模式也是一次 run：同样给一个会话对象，形状与 REPL 里一致，
            # 落盘也走同一条路——否则"短任务"和"长任务"就成了两套历史语义。
            if notice:
                console.print(f"[dim]{notice}[/]")
            _run_session_turn(
                console, options, _clean_user_input(cli_arguments.prompt), session, session_store
            )
            return 0
        # 这条说明交给 REPL 打：它得排在欢迎横幅之后，否则屏幕上第一行是个
        # 还没解释过的会话 id。
        _run_interactive_loop(console, options, session_store, session, notice)
    except KeyboardInterrupt:
        # 只在等输入时才会走到这里（跑任务时的 Ctrl-C 由 _run_session_turn 内部处理）。
        console.print()
    return 0


def _run_session_action(
    console: Console,
    session_store: SessionStore,
    action: str,
    session_id: str,
    *,
    assume_yes: bool,
) -> int:
    """执行 delete / archive / unarchive 之一，对齐 codex 的会话命令语义。

    codex 的 `archive / delete / unarchive` 是 CLI 子命令（`codex delete <SESSION>`），
    agentlab 保持自己的参数风格（`--delete <id>`），但语义照搬
    `session_archive_commands.rs`：

    - archive 只对活动会话生效，unarchive 只对归档生效，delete 两个区都找；
    - delete 默认交互确认（写 stderr、y/yes 才删），取消是正常出口（"Delete
      cancelled."），不是错误；
    - 非交互终端没有确认通道就拒绝执行——安全的默认值是"不删"。

    与 codex 的一处不同：codex 的 `--force` 要求 SESSION 是 UUID（名字有歧义，
    不敢静默删），agentlab 的 id 是唯一标识、没有名字层，所以 `--yes` 对任何
    合法 id 都成立。

    退出码跟随入口的口径：失败 2（`_resolve_session` 同款），成功 0。
    """
    try:
        if action == "delete" and not assume_yes:
            # 确认前先排除非法 ID 和同名冲突，删除时存储层还会在锁内复查。
            if session_store.find_session_path(session_id) is None:
                console.print(f"[red]没有找到会话 {escape(session_id)}[/]")
                return 2
            if not sys.stdin.isatty():
                # 没人能回答时没有"取消"可言——这是错误，不是用户说 n。
                # 对齐 codex：无 tty 又无 --force 直接报错退出。
                console.print(
                    "[red]非交互输入，无法确认删除[/][dim]（配 --yes 跳过确认，供脚本使用）[/]"
                )
                return 2
            if not _confirm_delete(console, session_id):
                # 取消是正常出口，对齐 codex 的 "Delete cancelled."。
                console.print("[dim]已取消删除[/]")
                return 0
        if action == "delete":
            action_succeeded = session_store.delete_session(session_id)
        elif action == "archive":
            action_succeeded = session_store.archive_session(session_id)
        else:
            action_succeeded = session_store.unarchive_session(session_id)
    except (ValueError, OSError) as error:
        console.print(f"[red]{escape(str(error))}[/]")
        return 2
    if not action_succeeded:
        scopes = {
            "delete": "活动区和归档区都没有",
            "archive": "活动区没有（可能已归档）",
            "unarchive": "归档区没有",
        }
        console.print(f"[red]没有找到会话 {escape(session_id)}[/]（{scopes[action]}）")
        return 2
    verbs = {"delete": "已删除", "archive": "已归档", "unarchive": "已恢复"}
    console.print(f"[green]{verbs[action]}[/] 会话 {escape(session_id)}")
    return 0


def _load_environment_files(root: Path) -> None:
    """两级 .env：先项目级（<root>/.env），再用户级（~/.agentlab/.env）。

    load_dotenv 默认不覆盖已存在的变量，所以先读的项目级优先——某项目专用的
    model / base_url 写在项目里，API key 放用户级兜底，任何目录启动都读得到。
    文件不存在时 load_dotenv 静默跳过，不用先判存在。
    """
    load_dotenv(root / ".env")
    load_dotenv(Path.home() / ".agentlab" / ".env")


if __name__ == "__main__":
    raise SystemExit(main())
