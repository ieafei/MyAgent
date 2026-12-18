"""命令行参数定义、互斥校验与会话管理操作归一化。"""

import argparse
from collections.abc import Sequence


def parse_cli_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agentlab",
        description="本地 agent：给它一句话，它自己看文件、改东西。",
    )
    parser.add_argument("prompt", nargs="?", help="一条任务；不给就进交互模式")
    parser.add_argument(
        "--resume",
        nargs="?",
        const=True,
        default=None,
        metavar="ID",
        help="不带值接着最近一个会话聊；带 ID 恢复指定会话（-l 查看 id；必须已存在）",
    )
    parser.add_argument(
        "--fork",
        nargs="?",
        const=True,
        default=None,
        metavar="ID",
        help="复制一个会话的历史开新枝继续聊（-l 查看 id；不带值 fork 最近一个）",
    )
    parser.add_argument(
        "-l",
        "--list-sessions",
        action="store_true",
        help="列出已有会话就退出（不进 REPL；id 供 --resume / --session 使用）",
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
        "--delete",
        metavar="ID",
        default=None,
        help="永久删除会话（活动区和归档区都找；先确认，--yes 跳过），完成后退出",
    )
    parser.add_argument(
        "--archive",
        metavar="ID",
        default=None,
        help="归档活动会话（移出 -l 主列表，--unarchive 可恢复），完成后退出",
    )
    parser.add_argument(
        "--unarchive",
        metavar="ID",
        default=None,
        help="恢复归档的会话到活动列表，完成后退出",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="配合 --delete：跳过确认直接删（供脚本用；非交互终端必须带它）",
    )
    parser.add_argument(
        "--session",
        default=None,
        metavar="ID",
        help="接上活动会话，ID 未占用时新建。归档仍占用 ID，请先 --unarchive ID",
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
    cli_arguments = parser.parse_args(argv)
    if "" in (
        cli_arguments.session,
        cli_arguments.resume,
        cli_arguments.fork,
        cli_arguments.delete,
        cli_arguments.archive,
        cli_arguments.unarchive,
    ):
        parser.error("会话 ID 不能为空")
    if cli_arguments.resume and cli_arguments.session:
        # 一个说"接最近的"、一个说"用这个 id"，同时给就是没说清要哪个。
        # 用 parser.error 而不是自己 print：argparse 会顺带打一行用法，退出码也统一是 2。
        parser.error("--resume 与 --session 不能同时使用")
    if cli_arguments.fork and (cli_arguments.resume or cli_arguments.session):
        # fork 自己就是"挑一个会话复制"，再给 resume/session 等于说了两个来源。
        parser.error("--fork 自己复制一个会话，不能和 --resume / --session 一起用")
    if cli_arguments.list_sessions and (
        cli_arguments.prompt or cli_arguments.resume or cli_arguments.session or cli_arguments.fork
    ):
        # 两件事：列会话、干活。同时给时"列完还干不干"没有直观答案，直接拒掉。
        parser.error(
            "--list-sessions 只负责列会话，不能和任务 / --resume / --session / --fork 一起用"
        )
    if cli_arguments.stats and (
        cli_arguments.prompt
        or cli_arguments.resume
        or cli_arguments.list_sessions
        or cli_arguments.fork
    ):
        # `--stats` 是"看一眼用量"，看完没有下文。允许带任务的话，用户就得猜
        # "是记完这一笔再打，还是先打旧的"——两种都能解释，所以不做这个猜测。
        # `--session` 例外：它的意思很明确，就是"只统计这个会话"。
        parser.error(
            "--stats 不能和任务 / --resume / --list-sessions / --fork 一起用（可以配 --session）"
        )
    # 会话管理三兄弟：互斥、不能和"开会话"的路径混用，`--yes` 只配 `--delete`。
    if (
        sum(
            value is not None
            for value in (cli_arguments.delete, cli_arguments.archive, cli_arguments.unarchive)
        )
        > 1
    ):
        parser.error("--delete / --archive / --unarchive 一次只能用一个")
    if cli_arguments.yes and cli_arguments.delete is None:
        parser.error("--yes 只能配 --delete（跳过删除确认）")
    if any((cli_arguments.delete, cli_arguments.archive, cli_arguments.unarchive)) and (
        cli_arguments.prompt
        or cli_arguments.resume
        or cli_arguments.fork
        or cli_arguments.session
        or cli_arguments.list_sessions
        or cli_arguments.stats
        or cli_arguments.check_policy is not None
    ):
        # 它们动的是历史文件，和"接下来进哪个会话"是两码事，混在一起没有直观答案。
        parser.error(
            "--delete / --archive / --unarchive 是「干完就退出」的操作，"
            "不能和任务 / --resume / --fork / --session / -l / --stats / --check-policy 一起用"
        )
    # 把三个互斥参数归一成一个 `(动作, id)` 二元组，main 里一个分支就够。
    cli_arguments.session_action = next(
        (
            (action, value)
            for action, value in (
                ("delete", cli_arguments.delete),
                ("archive", cli_arguments.archive),
                ("unarchive", cli_arguments.unarchive),
            )
            if value is not None
        ),
        None,
    )
    return cli_arguments
