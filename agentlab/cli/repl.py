"""对话：REPL 循环，以及一次 run 的编排。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），拆成子包后这一半负责"对话"：
REPL（读一行 → 执行 → 打印，再读下一行）和一次 run（跑任务 → 消化异常 → 记账 →
并进会话）。它持有 `Session` 句柄，不持有消息本身——消息归 `storage.session`。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import NamedTuple

from rich.console import Console
from rich.markup import escape

from ..assembly.assemble import _ask, _Options
from ..core.agent import StepLimitError
from ..core.textutil import strip_unencodable
from ..core.types import AgentResult
from ..llm.base import AuthError, LLMError
from ..storage import AgentRunUsage, Session, SessionStore
from ..tools.mcp_client import McpStartupError
from .render import _KEY_HINT, _approval, _print_sessions, _render, _stream_handler

log = logging.getLogger("agentlab.cli.repl")

_HELP = """:q / exit      退出（历史已落盘，下次 --resume 能接上）
:reset           开一个新会话（旧的留在磁盘上，可 --resume 回去）
:sessions        列出已有会话，标出当前这个
:help            显示这份说明
Ctrl-C           中断当前任务，不退出（历史保持中断前的状态）"""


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
    resume: bool | str | None,
    fork: bool | str | None,
    session_id: str | None,
    announce_new: bool,
) -> _ResolvedSession | None:
    """决定这次进程用哪个会话；出错时打印原因并返回 `None`。

    名字用 `resolve` 而不是 `open`：这条路径不一定会"打开"什么——不给参数时要新建，
    `--resume` 时是接最近或恢复指定，`--fork` 时是复制一份开新枝。"确定用哪个"才是
    它真正做的事。

    五种情况：不给参数按时间戳开新的；`--resume`（不带值）接最近一个；`--resume <ID>`
    恢复指定的**已存在**会话（对齐 codex 的 `codex resume <SESSION_ID>`，不存在就报错，
    "恢复"承诺了历史还在，不悄悄开空的）；`--fork`（不带值）/ `--fork <ID>` 复制一个
    会话的历史开新枝（对齐 codex 的 `codex fork <SESSION_ID>`——新 id、历史逐字节复制、
    之后两边各自追加互不影响；agentlab 没有 codex 的 picker，"选一个"由 `-l` + 带 ID
    承担，不带值默认 fork 最近，对应 codex 的 `--last`）；`--session <id>` 用指定 id
    （有就接上、没有就以它新建）。

    `--fork` 与 `--resume` / `--session` 的互斥由 `_parse_args` 保证，这里假定同一
    时刻至多一个非空。

    为什么 `--resume` 敢用 `nargs="?"` 吃一个值（3.22 曾因"会把任务吞成 id"拆成两个
    参数）：吞了就校验——值必须过 id 白名单、会话文件必须存在，否则明确报错并给出路，
    不存在"吞了就静默用"的路径。反倒是当初拆开的形态才是真坑：`--resume <ID>` 的 ID
    落到任务位置被当成新消息发给模型（2026-12-14 实测：花一次 API 钱把会话 id 当问题
    答了一遍）。误伤面也核对过：要被误吞成 id，任务字符串必须长成 `YYYYMMDD-HHMMSS`
    且恰好有同名会话文件，现实任务不长这样。`--fork` 同构，理由完全一样。

    错误路径**不猜**：要恢复/复制的会话不存在时若悄悄开个空会话，用户会以为历史还在；
    `--resume` 而一个会话都没有，也直接说清楚，不顺手造一个。

    说明（`notice`）为什么要返回字符串而不是直接打印：REPL 的横幅得先出（它解释了下面
    那一屏是什么），会话 id 排在横幅之后才读得顺；单发模式又没有横幅。把"说什么"和
    "什么时候说"分开，两种顺序就都对得上。
    """
    if fork:
        # fork 源只认活动区（对齐 codex：归档会话不在 fork 的视野里，先 --unarchive）。
        if isinstance(fork, str):
            try:
                # `path()` 先过 id 白名单（挡住 `../../etc/passwd` 这类拼路径的），再问文件在不在。
                source_path = store.path(fork)
            except ValueError as exc:
                console.print(f"[red]{exc}[/]")
                return None
            if not source_path.exists():
                console.print(
                    f"[red]没有会话 {escape(fork)}[/]"
                    f"[dim]：-l 查看现有会话；fork 只认活动会话，归档的先 --unarchive[/]"
                )
                return None
            source_id = fork
        else:
            latest = store.latest()
            if latest is None:
                console.print(
                    f"[red]还没有任何会话可以 fork[/]（目录 {store.directory}）"
                    "[dim]：直接运行 agentlab 开一个新的[/]"
                )
                return None
            source_id = latest.id
        new_session = store.fork_session(source_id, _new_session_id(store))
        if new_session is None:
            # 存在性上面已查过，走到这里只可能是同一秒里被别的进程删了。
            console.print(f"[red]会话 {escape(source_id)} 不见了，fork 没有发生[/]")
            return None
        return _ResolvedSession(
            new_session,
            f"从 {source_id} fork 出 {new_session.id}"
            f" · 接上 {len(new_session.messages)} 条历史",
        )

    if isinstance(resume, str):
        try:
            # `path()` 先过 id 白名单（挡住 `../../etc/passwd` 这类拼路径的），再问文件在不在。
            path = store.path(resume)
        except ValueError as exc:
            # 异常的 message 本身已经写了"非法会话 id：…（白名单）"，别再套一层"不是合法的"。
            console.print(f"[red]{exc}[/]")
            return None
        if not path.exists():
            console.print(
                f"[red]没有会话 {escape(resume)}[/]"
                f"[dim]：-l 查看现有会话；要以这个 id 新建，用 --session {escape(resume)}[/]"
            )
            return None
        session = store.open(resume)
        return _ResolvedSession(
            session, f"会话 {session.id} · 接上 {len(session.messages)} 条历史"
        )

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
            _print_sessions(console, store, session.id)
            continue
        if line in {":h", ":help", "?"}:
            console.print(_HELP)
            continue

        # 传的是句柄。失败时 `_run` 不追加任何东西，会话自然停在上一轮。
        _run(console, options, line, session, store)


def _run(
    console: Console,
    options: _Options,
    text: str,
    session: Session,
    store: SessionStore,
) -> None:
    """跑一条任务、把结果画出来、把这一轮并进会话。**异常在这里消化掉**，REPL 才能活下去。"""
    started = time.perf_counter()
    # 用量在这里建、也在这里用完：它不跨 run 持有状态，只是往文件里追加一行。
    run_usage = AgentRunUsage()
    # 一次 run 只有两种结论：跑完了（`result` 有值）或者没跑完（`error` 有值）。
    # 失败分支**不 return**，而是记下原因走到下面同一个记账块——成功与失败只差调哪个
    # `append_*`，「写不进用量就打红字、不中断」只该写一份。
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
        # 记进来只会让用量变成噪声。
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
    except McpStartupError as exc:
        # required MCP server 起不来：配置问题（改 .agentlab/mcp.toml），不是实现 bug，
        # 所以不给"这是实现问题"的提示、也不留 traceback。
        console.print(f"[red]MCP 服务起不来[/]：{exc}")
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
            run_usage.append_result(
                result, session_id=session.id, prompt=text, elapsed_ms=elapsed_ms
            )
        elif error is not None:
            # 步数由调用方传：只有 `StepLimitError` 自带真实步数，其余几支确实不知道走了
            # 几步，给 0 并在汇总里表现为"token 是下限"。在这里 `getattr` 猜的话，
            # 真 0（第 0 步就挂）和假 0（跑了 5 步但拿不到数）会混成同一个值。
            run_usage.append_error(
                error,
                session_id=session.id,
                prompt=text,
                elapsed_ms=elapsed_ms,
                step_count=step_count,
            )
    except OSError as write_error:
        # 账是附属品：磁盘满、`HOME` 只读都不该毁掉这一轮已经拿到的回答，
        # 也不该把上面那个真正的错误盖掉。口径与下面 `store.save` 一致。
        console.print(f"[red]运行用量落盘失败[/]：{write_error}")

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
    # 账在渲染之前就已经记完：渲染只是往终端打，而用量该记的是"这次运行花了多少"——
    # 即使终端是管道、`_render` 中途断了（BrokenPipe），这笔账也已经成立。
    _render(console, result, elapsed_ms)
