"""文件 10：终端客户端。

前面九个文件合起来已经能完成任务，但没有东西把它交到人手里——这个文件就是那个入口。

它自己不当会话，也不当 agent。状态按寿命分三层（goal-and-design 4.14），本文件只活在
**进程层**：读一行、把任务交给一次 run、把结果画出来。会话内容归 `session.py`，run 的
状态归每次新建的 `Agent`，两者都不在这里驻留。所以既不是"一个常驻 agent"，也不是
"进程 = 会话"——进程只是这两者的宿主。

它只做三件事，不做别的：

1. **装配**（`_options` / `_client` / `_ask`）：读环境、建客户端、注册工具、建 `Agent`；
2. **对话**（`_interactive_loop` / `_run`）：REPL（读一行 → 执行 → 打印，再读下一行）
   循环，持有 `Session` 句柄，不持有消息本身；
3. **展示**（`_stream_handler` / `_render`）：过程看事件流（第几步、要调什么工具、
   成了没有），结果看 `AgentResult`（回答 + 账）。

**不做的事**：不路由、不鉴权、不做 Web。本地单用户，一个进程一个 REPL（goal-and-design 1.4）。

**会话从哪来**：进程启动时问 `SessionStore` 要一个 `Session`——`--resume` 接最近一个、
`--session <id>` 用指定 id（有就接上，没有就以该 id 开）、都不给就按时间戳开一个新的。
之后每轮只调 `store.save(session, *这一轮的新消息)`，而"先写盘、写成功才更新内存"的顺序
由 store 保证。所以 `:q` 之后历史还在，`:sessions` 能列出来，`--resume` 能接着聊——
4.14 那句话（历史归会话层所有）第一次有了磁盘上的证据。单发模式（`agentlab "任务"`）
走同一条路，不另开一套"短任务不留痕"的语义。
想先看看有哪些会话再决定接哪个，用 `agentlab --list-sessions` 直接列完退出，不必为了
敲 `:sessions` 先开一个 REPL（会话 id 是给 `--session` 用的，所以它得能在启动前看到）。

**账本**：每次运行结束往 `~/.agentlab/ledger.jsonl` 记一行（`ledger.py`），`--stats` 打总量。
账是附属品——写不进去只提示一句，不影响这一轮已经拿到的回答，也不打断 REPL。
审批**不在这里做判断**：`shell` 工具在执行前自己 `await approve(...)`，入口只提供
"把命令打出来、读一个 y/N"的实现（`_approval`），而不是在注册表上加钩子（3.14 的教训）。

**边跑边说，但只说结构，不说 token。** 过程靠 `events.py` 的四个事件实时画出来；
模型的正文仍然整包返回，所以回答是一次性打出来的 Markdown，不是逐字冒。逐 token
流式要动 `LLMClient.complete` 的返回类型，是另一件事，别混在这里做。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from dotenv import load_dotenv
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from .encodable import strip_unencodable
from .events import (
    AssistantReplied,
    Event,
    EventHandler,
    StepStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from .ledger import RunLedger, RunSummary
from .llm.base import AuthError, LLMError
from .llm.openai_compat import DEFAULT_BASE_URL, OpenAIClient
from .loop import Agent, AgentResult, StepLimitError
from .session import Session, SessionStore
from .spill import SpillStore
from .tools.builtin.fetch import make_fetch_tool
from .tools.builtin.fs import make_file_tools
from .tools.builtin.shell import Approver, make_shell_tool
from .tools.registry import ToolRegistry
from .types import Message

log = logging.getLogger("agentlab.cli")

SYSTEM_PROMPT = """你是运行在用户本机终端里的 agent，工作区根目录是 {root}。

工具分三类：
- 文件：list_files / read_file / grep / write_file / edit_file。路径必须在工作区内。
- 网络：fetch。GET 一个 http/https 地址，返回状态码与正文。只读、无副作用，不需要确认。
- shell：在工作区根目录执行一条命令（测试、构建、git、格式转换）。**每次执行前，
  用户都会看到完整命令并要求确认**，所以命令要写完整、能独立读懂。

先看清楚再动手：不确定路径就先 list_files / grep 确认，不要凭猜改文件。
读、写、改文件优先用专用工具——它们有路径约束，报错也更清楚。
改完用一两句话说明改了什么；失败就如实说失败，不要编造结果。
命令被拒绝时不要原样重试，换一种做法或直接问用户。

只做用户要求的事：**不要顺手新建记忆、笔记、TODO 这类文件**，也不要改与任务无关的文件。
真要落盘，先问一句。"""

_HELP = """:q / exit      退出（历史已落盘，下次 --resume 能接上）
:reset           开一个新会话（旧的留在磁盘上，可 --resume 回去）
:sessions        列出已有会话，标出当前这个
:help            显示这份说明
Ctrl-C           中断当前任务，不退出（历史保持中断前的状态）"""

_KEY_HINT = "（检查 .env 里的 AGENTLAB_API_KEY；没有就 cp .env.example .env）"

def _new_session_id(store: SessionStore) -> str:
    """给新会话起 id：本地时间戳，同一秒撞车就加 `-2`、`-3`。

    为什么是时间戳：这个名字人要能在 `:sessions` 里读、要能敲进 `--resume`。
    时间戳可读也可排序，uuid 两头都不占。撞车只在"同一秒内起两个进程"时发生，
    循环加后缀比为此引入 uuid 便宜。

    为什么需要 `store` 参与：光有 `strftime` 不知道这个名字是否已被占用，
    `-2` 后缀得先问一下磁盘（`path()` 顺便把 id 白名单过一遍）。
    """
    base = time.strftime("%Y%m%d-%H%M%S")
    candidate, n = base, 1
    while store.path(candidate).exists():
        n += 1
        candidate = f"{base}-{n}"
    return candidate


@dataclass(frozen=True, slots=True)
class _Options:
    """一次进程启动后不再变化的东西。放一起是为了传参时不用排七个位置参数。"""

    root: Path
    system: str
    max_steps: int
    model: str | None


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """console script 的入口：`agentlab` 或 `agentlab "一条任务"`。

    同步函数：参数解析、日志、`.env` 都是"进程级"的事，不需要事件循环参与。
    """
    args = _parse_args(argv)
    # 加载 .env 是入口的职责，库不该改调用方的环境（见 OpenAIClient.from_env 的注释）。
    load_dotenv(".env")
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",  # 日志行自己带 [loop]/[think] 前缀，不必再叠一层格式
    )

    console = Console()
    options = _Options(
        # 不改进程 cwd：用户在哪个目录敲命令，和 agent 被授权动哪个目录，是两件事。
        root=Path(args.root).expanduser().resolve(),
        system=args.system or SYSTEM_PROMPT.format(root=Path(args.root).expanduser().resolve()),
        max_steps=args.max_steps,
        model=args.model,
    )

    if not options.root.is_dir():
        console.print(f"[red]工作区不存在或不是目录[/]：{options.root}")
        return 2

    store = SessionStore()
    # `--list-sessions` 在开会话之前处理：它只是"看看有哪些"，看完就退出，不该顺手
    # 新建一个空会话文件（新会话要等第一轮 save 才落盘，但没必要连对象都造）。
    if args.list_sessions:
        _list_sessions(console, store)
        return 0
    # `--stats` 同理，且它连会话都不需要：账本按运行记，不按进程记。
    # 带 `--session` 时只统计那个会话——账本里 session_id 是一列，不是文件。
    if args.stats:
        if args.session:
            _print_session_stats(console, args.session)
        else:
            _print_stats(console)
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
        help="打印运行账本汇总（次数 / 步数 / token / 缓存命中率）就退出；带 --session 只看该会话",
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
        # `--stats` 是"看一眼账本"，看完没有下文。允许带任务的话，用户就得猜
        # "是记完这一笔再打，还是先打旧的"——两种都能解释，所以不做这个猜测。
        # `--session` 例外：它的意思很明确，就是"只统计这个会话"。
        parser.error("--stats 不能和任务 / --resume / --list-sessions 一起用（可以配 --session）")
    return args


# ---------------------------------------------------------------------------
# 会话：这次进程接着谁聊
# ---------------------------------------------------------------------------


class _ResolvedSession(NamedTuple):
    """`_resolve_session` 的结果：用哪个会话，以及该对用户说的一句话。

    用命名元组而不是裸 `tuple[Session, str]`：`resolved_session.session` /
    `resolved_session.notice` 一眼看得出是什么，解包成 `session, notice = resolved_session`
    也仍然成立。
    """

    session: Session
    notice: str


def _resolve_session(
    console: Console,
    store: SessionStore,
    *,
    resume: bool,
    session_id: str | None,
    announce_new: bool,
) -> _ResolvedSession | None:
    """决定这次进程用哪个会话；出错时打印原因并返回 `None`。

    名字用 `resolve` 而不是 `open`：这条路径不一定会"打开"什么——不给参数时要新建，
    `--resume` 时是查最近一个。"确定用哪个"才是它真正做的事。

    三种情况：`--resume` 接最近一个、`--session <id>` 用指定 id（有就接上、没有就开）、
    两个都不给就按时间戳开一个新的。

    为什么不是 `--resume [id]`：`nargs="?"` 会把 `agentlab --resume "跑个测试"` 里的
    任务当成 id 吃掉（实测踩到），于是"带 id 续"和"不带 id 续最近"必须分成两个参数。

    错误路径**不猜**：要接的会话不存在时若悄悄开个空会话，用户会以为历史还在；
    `--resume` 而一个会话都没有，也直接说清楚，不顺手造一个。

    说明（`notice`）为什么要返回字符串而不是直接打印：REPL 的横幅得先出（它解释了下面
    那一屏是什么），会话 id 排在横幅之后才读得顺；单发模式又没有横幅。把"说什么"和
    "什么时候说"分开，两种顺序就都对得上。
    """
    if resume:
        latest = store.latest()
        if latest is None:
            console.print(
                f"[red]还没有任何会话可以续[/]（目录 {store.directory}）"
                "[dim]：直接运行 agentlab 开一个新的[/]"
            )
            return None
        return _ResolvedSession(latest, f"会话 {latest.id} · 接上 {len(latest.messages)} 条历史")

    if session_id:
        try:
            # `path()` 先过 id 白名单（挡住 `../../etc/passwd` 这类拼路径的），再问文件在不在。
            path = store.path(session_id)
        except ValueError as exc:
            # 异常的 message 本身已经写了"非法会话 id：…（白名单）"，别再套一层"不是合法的"。
            console.print(f"[red]{exc}[/]")
            return None
        if path.exists():
            session = store.open(session_id)
            return _ResolvedSession(
                session, f"会话 {session.id} · 接上 {len(session.messages)} 条历史"
            )
        return _ResolvedSession(
            Session(id=session_id), f"会话 {session_id}（新建，:q 退出，历史落盘）"
        )

    session = Session(id=_new_session_id(store))
    notice = f"会话 {session.id}（:q 退出，历史落盘）" if announce_new else ""
    return _ResolvedSession(session, notice)


# ---------------------------------------------------------------------------
# 一次任务
# ---------------------------------------------------------------------------


async def _ask(
    text: str,
    history: Sequence[Message],
    options: _Options,
    on_event: EventHandler | None = None,
    approve: Approver | None = None,
) -> AgentResult:
    """跑一次任务：临时建客户端和注册表，跑完关掉。

    为什么每次重建而不是"进程启动时建一次"：`httpx.AsyncClient` 绑定 event loop，
    而这个入口用 `asyncio.run()` 跑任务——每次调用都是一个新循环。
    要么把整个 REPL 塞进一个循环里（输入就得走线程），要么每次重建（代价是重连一次 TCP）。
    选后者：一行 `asyncio.run` 换来 Ctrl-C 干净中断，值。
    """
    client = _client(options.model)
    # 大输出的副本写在工作区里：`read_file` 的沙箱本来就能读到它，模型照提示语里的路径
    # 就能把被压缩掉的全文读回来，不必重跑一遍命令。
    spill = SpillStore(options.root)
    registry = ToolRegistry(spill=spill)
    for tool in make_file_tools(options.root):
        registry.register(tool)
    registry.register(make_fetch_tool(spill))
    # approve 只透传，不看内容：`_ask` 的职责是"跑任务"，不该知道终端长什么样。
    registry.register(make_shell_tool(options.root, approve, spill))
    agent = Agent(
        client=client,
        registry=registry,
        system_prompt=options.system,
        max_steps=options.max_steps,
    )
    try:
        return await agent.run(text, history, on_event=on_event)
    finally:
        await client.aclose()


def _client(model: str | None) -> OpenAIClient:
    """`--model` 只是临时覆盖，不写回环境变量：环境是用户的环境。"""
    if model is None:
        return OpenAIClient.from_env()
    api_key = os.environ.get("AGENTLAB_API_KEY", "")
    if not api_key:
        # 抛 AuthError 而不是 LLMError：走 `_run` 的鉴权分支，用户能拿到"去配 key"的提示，
        # 而不是一句干巴巴的 `LLMError：缺少 ...`。
        raise AuthError("缺少 AGENTLAB_API_KEY")
    return OpenAIClient(
        api_key=api_key,
        model=model,
        base_url=os.environ.get("AGENTLAB_BASE_URL", DEFAULT_BASE_URL),
    )


# ---------------------------------------------------------------------------
# 交互
# ---------------------------------------------------------------------------


def _clean_input(text: str) -> str:
    """终端读进来的一行，先洗掉"看不见的坏字符"再进历史。

    `sys.stdin` 遇到不合法的 UTF-8 字节不报错，而是把它们换成没有字形的标记字符
    （PEP 383）。中英文输入法切换时终端可能多送半个字节，于是输入里夹了一个屏幕
    上完全看不见的字符；它跟着进历史，下一轮请求编码时才抛 `UnicodeEncodeError`。

    粘贴的文本里也可能带半个 emoji，同样是编不出去的残片，一并删掉。
    """
    return strip_unencodable(text)


def _interactive_loop(
    console: Console,
    options: _Options,
    store: SessionStore,
    session: Session,
    note: str = "",
) -> None:
    """REPL：读一行（Read）→ 跑一次 run（Eval）→ 打印（Print）→ 回到读，直到 EOF/退出。

    这里唯一的会话状态是一个 `Session` 句柄，消息本身归会话层（4.14 R2）：
    UI 只在"这一轮说给谁听"的意义上引用它，不解释、不裁剪、不改写内容。
    句柄由 `_resolve_session` 交进来（可能来自 `--resume` 的磁盘），之后每次改动都
    经 `store.save()` 落盘——UI 自己不碰文件，也不决定"存哪一份"。
    """
    # 显示 `--model` 或环境里的 AGENTLAB_MODEL；两者都没有时 from_env() 会自己报错，不必猜。
    model = options.model or os.environ.get("AGENTLAB_MODEL") or "（未设置模型）"
    console.print(
        f"[bold]agentlab[/] [dim]·[/] {model} "
        f"[dim]·[/] 工作区 {options.root} [dim]·[/] 最多 {options.max_steps} 步"
    )
    console.print("[dim]输入任务，:help 看命令，:q 退出[/]\n")
    if note:
        # 排在横幅之后：先说"这是什么"，再说"接着哪个会话"。
        console.print(f"[dim]{note}[/]")

    while True:
        try:
            line = _clean_input(console.input("[bold cyan]›[/] ")).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]再见[/]")
            return

        if not line:
            continue
        if line in {":q", ":quit", "exit", "quit"}:
            console.print(f"[dim]再见 · 会话 {session.id} 已落盘[/]")
            return
        if line == ":reset":
            # 换一个新会话，而不是让 UI 去 clear 会话内部的 list：所有权在会话层。
            # 也**不删旧文件**：存储是只追加的，删文件等于把"可回退"这个好处丢掉。
            session = Session(id=_new_session_id(store))
            console.print(f"[dim]已换新会话 {session.id}（上一个留在磁盘上）[/]")
            continue
        if line == ":sessions":
            _list_sessions(console, store, session.id)
            continue
        if line in {":h", ":help", "?"}:
            console.print(_HELP)
            continue

        # 传的是句柄。失败时 `_run` 不追加任何东西，会话自然停在上一轮。
        _run(console, options, line, session, store)


def _list_sessions(console: Console, store: SessionStore, current: str | None = None) -> None:
    """列出磁盘上的会话：最近更新的在前；`current` 给了就用 `*` 标出它。

    条数用 `store.open()` 读回再数，而不是数文件行数：读回时会按 `max_messages`
    裁剪，所以显示的是"下次 `--resume` 真能接上多少条"，那才是用户关心的数字。
    一次遍历读全文在本地单用户的量级上无所谓；真要快，得让 store 缓存元信息，
    那是另一件事。
    """
    ids = store.ids()
    if not ids:
        console.print(f"[dim]还没有会话（目录 {store.directory}）[/]")
        return
    console.print(f"[dim]{len(ids)} 个会话（最近更新的在前）· {store.directory}[/]")
    for session_id in ids:
        session = store.open(session_id)
        mark = "[bold cyan]*[/] " if session_id == current else "  "
        when = time.strftime("%m-%d %H:%M", time.localtime(session.updated_at))
        console.print(
            f"{mark}[bold]{escape(session_id)}[/] [dim]{len(session.messages)} 条 · {when}[/]"
        )


def _print_stats(console: Console) -> None:
    """打印账本总量。只排版，不计算——聚合全在 `RunSummary` 里，那份算术可以脱离终端验。

    空账本不打印一串 0：`0 次运行 · 平均 0 步` 看着像坏了，实际是"还没跑过"。
    """
    ledger = RunLedger()
    summary = ledger.summary()
    if not summary.run_count:
        console.print(f"[dim]账本还是空的（{ledger.path}）：跑一条任务就会记一笔[/]")
        return
    _print_summary(console, summary, where=str(ledger.path))


def _print_session_stats(console: Console, session_id: str) -> None:
    """只打印一个会话的账。和"全部"分开，是因为两种情况的空值该说两句不同的话。"""
    ledger = RunLedger()
    summary = ledger.summary_of_session(session_id)
    if not summary.run_count:
        console.print(f"[dim]会话 {escape(session_id)} 在账本里还没有记录（{ledger.path}）[/]")
        return
    _print_summary(console, summary, where=f"会话 {escape(session_id)}")


def _print_summary(console: Console, summary: RunSummary, *, where: str) -> None:
    """两行：跑了多少次、花了多少。`where` 说明这份汇总是"哪儿的"。"""
    console.print(
        f"{summary.run_count} 次运行 · 成功 {summary.success_count} / "
        f"失败 {summary.failure_count} · [dim]{where}[/]"
    )
    console.print(
        f"步数 {summary.step_count}（平均 {summary.average_steps:.1f}）· "
        f"in {summary.usage.input_tokens} / out {summary.usage.output_tokens} / "
        f"缓存 {summary.usage.cached_input_tokens}（命中 {summary.cache_hit_rate:.0%}）· "
        f"平均 {summary.average_elapsed_ms}ms"
    )
    if summary.failure_count:
        # 失败路径拿不到 `Usage`（异常时没有 `Completion` 回来），那几个字段是 0。
        # 不说明的话，用户会以为失败真的没花钱——恰恰相反，步数用尽是跑满了才抛。
        console.print("[dim]失败的运行没有 token 数据，上面的合计是下限[/]")


def _run(
    console: Console,
    options: _Options,
    text: str,
    session: Session,
    store: SessionStore,
) -> None:
    """跑一条任务、把结果画出来、把这一轮并进会话。**异常在这里消化掉**，REPL 才能活下去。"""
    started = time.perf_counter()
    # 账本在这里建、也在这里用完：它不跨 run 持有状态，只是往文件里追加一行。
    ledger = RunLedger()
    # 一次 run 只有两种结论：跑完了（`result` 有值）或者没跑完（`error` 有值）。
    # 失败分支**不 return**，而是记下原因走到下面同一个记账块——成功与失败只差调哪个
    # `append_*`，「写不进账本就打红字、不中断」只该写一份。
    result: AgentResult | None = None
    error: BaseException | None = None
    step_count = 0
    try:
        # 订阅者与审批都在 `_run` 里建：两者都需要 console，而 `_ask` 不该知道终端存在。
        # 每 run 各新建一个，不跨 run 复用——它们和这次 `asyncio.run()` 的循环同寿。
        result = asyncio.run(
            _ask(
                text,
                session.messages,
                options,
                on_event=_stream_handler(console),
                approve=_approval(console),
            )
        )
    except KeyboardInterrupt:
        # 中断不记账：这是用户主动取消，不是这次 run 的结论；REPL 里按得频繁，
        # 记进来只会让账本变成噪声。
        console.print("\n[yellow]已中断[/] [dim]历史保持中断前的状态[/]")
        return
    except asyncio.CancelledError:
        # Ctrl-C 落在 asyncio 内部时，`run_until_complete` 的 future 可能以
        # CancelledError 结束——它是 BaseException，既不会被 KeyboardInterrupt 接住，
        # 也不会被下面的 Exception 兜底，不单独处理就是一条裸 traceback。
        console.print("\n[yellow]已中断[/] [dim]历史保持中断前的状态[/]")
        return
    except StepLimitError as exc:
        console.print(f"[red]步数用尽[/]：{str(exc).strip()}[dim]（--max-steps 可调）[/]")
        # 这一支最该记：它把 `--max-steps` 步的 token 全花掉了才抛出来，步数是真值。
        error, step_count = exc, exc.steps
    except AuthError as exc:
        # 放在 LLMError 之前：这一类的自救动作是"去配 key"，和其他错误完全不同。
        console.print(f"[red]鉴权失败[/]：{exc}")
        if "AGENTLAB_API_KEY" not in str(exc):  # 适配器自己已经说了缺 key 就别复读
            console.print(f"[dim]{_KEY_HINT}[/]")
        error = exc
    except LLMError as exc:
        # 类名比 message 有用：RateLimitError 等一分钟、NetworkError 查网络，动作不同。
        console.print(f"[red]{type(exc).__name__}[/]：{exc}")
        error = exc
    except Exception as exc:  # noqa: BLE001 - 兜底：一次任务的未知异常不该带走整个进程
        # 上面四类覆盖不到的就是我们的 bug。留 traceback 进日志，终端只给一行，
        # 否则一次畸形响应就能让整个 REPL 退出，前面几轮的上下文全白跑。
        log.exception("任务执行失败（未预期异常）")
        console.print(f"[red]{type(exc).__name__}[/]：{exc}")
        console.print("[dim]这是实现问题，已跳过本次任务（-v 可看堆栈）[/]")
        error = exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    try:
        if result is not None:
            ledger.append_result(result, session_id=session.id, prompt=text, elapsed_ms=elapsed_ms)
        elif error is not None:
            # 步数由调用方传：只有 `StepLimitError` 自带真实步数，其余几支确实不知道走了
            # 几步，给 0 并在汇总里表现为"token 是下限"。在这里 `getattr` 猜的话，
            # 真 0（第 0 步就挂）和假 0（跑了 5 步但拿不到数）会混成同一个值。
            ledger.append_error(
                error,
                session_id=session.id,
                prompt=text,
                elapsed_ms=elapsed_ms,
                step_count=step_count,
            )
    except OSError as write_error:
        # 账是附属品：磁盘满、`HOME` 只读都不该毁掉这一轮已经拿到的回答，
        # 也不该把上面那个真正的错误盖掉。口径与下面 `store.save` 一致。
        console.print(f"[red]运行账本落盘失败[/]：{write_error}")

    if result is None:
        # 没拿到结果，说明上面某一支已经打印过原因；历史保持原样，这一轮到此为止。
        return

    # 切出本轮新增的消息：最后一条 user 之后的部分。不能用长度切——`Agent.run` 入场
    # 会把前缀压短，返回的 messages 比传进去的少几行。
    last_user_index = max(i for i, m in enumerate(result.messages) if m.role == "user")
    turn_messages = result.messages[last_user_index:]
    # 只追加原始消息，**不写回压缩结果**（4.14 R1）：压掉的是"这轮模型看到了什么"，
    # 而会话要留的是"双方交换过什么"。下一次 run 的入口会重新按预算压一遍。
    try:
        store.save(session, *turn_messages)
    except OSError as exc:
        # store 的顺序是"先写盘、成功才更新内存"，所以失败时磁盘和内存都没有这一轮
        # ——两边一致，只是这轮对话丢了。提示一句，别让用户以为历史接上了。
        # 其他异常（编码、bug）交给上面的兜底分支。
        console.print(f"[red]历史落盘失败[/]：{exc}")
    # 账在渲染之前就已经记完：渲染只是往终端打，而账本该记的是"这次运行花了多少"——
    # 即使终端是管道、`_render` 中途断了（BrokenPipe），这笔账也已经成立。
    _render(console, result, elapsed_ms)


def _approval(console: Console) -> Approver:
    """shell 的审批：把命令原样打出来，读一个 y/N。

    每 run 新建一把锁：审批必须串行，否则 `execute_all` 并发跑两条 shell 时，两个提示会
    同时抢 stdin。锁不能跨 run 复用——它跟着 `asyncio.run()` 的那个循环生灭。

    非交互输入（管道、重定向）直接拒绝：没人能回答时，安全的默认值是"不执行"。
    """
    lock = asyncio.Lock()
    interactive = sys.stdin.isatty()

    async def approve(command: str, cwd: str) -> bool:
        if not interactive:
            console.print("[yellow]非交互输入，shell 命令已拒绝[/]")
            return False
        async with lock:
            console.print()
            console.print(
                f"[bold]即将执行[/] [dim]{escape(cwd)}$[/] {escape(command)}",
                highlight=False,
            )
            # markup=False：`[y/N]` 里的方括号会被 rich 当成样式标签吃掉，提示就只剩"允许执行吗？"
            answer = await asyncio.to_thread(
                console.input, "  允许执行吗？[y/N] ", markup=False
            )
        return answer.strip().lower() in {"y", "yes"}

    return approve


# ---------------------------------------------------------------------------
# 展示
# ---------------------------------------------------------------------------


def _stream_handler(console: Console) -> EventHandler:
    """把事件流画成终端上的进度行：每步一行标题，每个工具两行（要做什么 / 结果）。

    闭包持有 `console`，因为订阅者只在这一屏里活着；事件本身不知道终端存在，
    `loop` 更不知道——它只管把 `Event` 交给回调。

    为什么不画 spinner：那需要一个能后台重绘的对象（rich 的 `Live`），而事件回调
    要求立即返回，两者凑一起要多管一层生命周期。一行"第 N 步"已经能说明
    "请求发出去了、没卡死"，够用。
    """

    def on_event(event: Event) -> None:
        if isinstance(event, StepStarted):
            console.print(f"[dim]· 第 {event.step} 步[/]")
        elif isinstance(event, AssistantReplied):
            # 只有"要动手"那一轮的说明才在这里打。收尾轮的回答由 `_render` 用
            # Markdown 重画一遍，先打一次就成了重复。
            if event.text.strip() and event.stop_reason != "end_turn":
                console.print(f"  [dim]{escape(_clip(event.text, 120))}[/]")
        elif isinstance(event, ToolCallStarted):
            # escape：参数是模型给的任意文本，里面一个 [ 就会被 rich 当成标记吃掉。
            console.print(
                f"  [dim]↳[/] {escape(event.name)} "
                f"[dim]{escape(_clip(event.arguments, 70))}[/]"
            )
        elif isinstance(event, ToolCallFinished):
            mark = "[red]✗[/]" if event.is_error else "[green]✓[/]"
            console.print(f"    {mark} {escape(event.name)} [dim]· {event.chars} 字符[/]")

    return on_event


def _render(console: Console, result: AgentResult, latency_ms: int) -> None:
    """收尾：回答 + 账。

    顺序是刻意的：人先要答案，再关心花了多少钱。轨迹已经不在这里打了——过程
    在跑的时候就由 `_stream_handler` 一行行画完，重打一遍只会让第 5 步之后的屏幕没法看。
    """
    text = result.last_llm_text.strip()
    console.print()
    if text:
        console.print(Markdown(text))
    else:
        console.print("[dim]（这一轮模型没有给出最终回答）[/]")

    console.print()
    console.print(
        f"[dim]{result.steps} 步 · in {result.usage.input_tokens} / "
        f"out {result.usage.output_tokens} · 缓存 {result.usage.cached_input_tokens} · "
        f"{latency_ms}ms · {result.model or '未知模型'}[/]"
    )


def _clip(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


if __name__ == "__main__":  # pragma: no cover - 手动调试用
    raise SystemExit(main())
