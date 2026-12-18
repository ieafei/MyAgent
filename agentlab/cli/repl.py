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

from ..assembly.assemble import AgentOptions, run_agent
from ..core.agent import StepLimitError
from ..core.textutil import strip_unencodable
from ..core.types import AgentResult
from ..llm.base import AuthError, LLMError
from ..storage import AgentRunUsage, Session, SessionStore
from ..tools.mcp.errors import McpStartupError
from .render import (
    _KEY_HINT,
    _create_shell_approver,
    _create_stream_handler,
    _print_sessions,
    _render_run_summary,
)

log = logging.getLogger("agentlab.cli.repl")

_HELP = """:q / exit      退出（历史已落盘，下次 --resume 能接上）
:reset           开一个新会话（旧的留在磁盘上，可 --resume 回去）
:sessions        列出已有会话，标出当前这个
:help            显示这份说明
Ctrl-C           中断当前任务，不退出（历史保持中断前的状态）"""


def _generate_session_id(session_store: SessionStore, *, previous_id: str | None = None) -> str:
    """给新会话起 id：本地时间戳，同一秒撞车就加 `-2`、`-3`。

    为什么是时间戳：这个名字人要能在 `:sessions` 里读、要能敲进 `--resume`。
    时间戳可读也可排序，uuid 两头都不占。撞车只在"同一秒内起两个进程"时发生，
    循环加后缀比为此引入 uuid 便宜。

    归档会话以后还能恢复，所以两个区的名字都要避开。
    """
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    session_id = timestamp
    collision_index = 1
    while session_id == previous_id or session_store.is_id_in_use(session_id):
        collision_index += 1
        session_id = f"{timestamp}-{collision_index}"
    return session_id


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
    session_store: SessionStore,
    *,
    resume: bool | str | None,
    fork: bool | str | None,
    session_id: str | None,
    announce_new: bool,
) -> _ResolvedSession | None:
    """解析会话选项。存储层统一检查两区，CLI 只决定是否允许新建和如何提示。"""
    try:
        if fork:
            if isinstance(fork, str):
                source_id = fork
            else:
                latest_session = session_store.get_latest_session()
                if latest_session is None:
                    console.print("[red]还没有可以复制的活动会话，请先创建会话[/]")
                    return None
                source_id = latest_session.id
            new_session = session_store.fork_session(source_id, _generate_session_id(session_store))
            if new_session is None:
                console.print(f"[red]没有会话 {escape(source_id)}，请用 -l 查看已有会话[/]")
                return None
            return _ResolvedSession(
                new_session,
                f"从 {source_id} fork 出 {new_session.id}"
                f" · 接上 {len(new_session.messages)} 条历史",
            )

        if isinstance(resume, str):
            session = session_store.open_session(resume, create_if_missing=False)
        elif resume:
            latest_session = session_store.get_latest_session()
            if latest_session is None:
                console.print("[red]还没有可以恢复的活动会话，请先创建会话[/]")
                return None
            session = latest_session
        elif session_id is not None:
            session = session_store.open_session(session_id)
        else:
            session = Session(id=_generate_session_id(session_store))
    except (ValueError, OSError) as error:
        console.print(f"[red]{escape(str(error))}[/]")
        return None

    if session.file_version is not None:
        notice = f"会话 {session.id} · 接上 {len(session.messages)} 条历史"
    elif announce_new or session_id is not None:
        notice = f"会话 {session.id}（新建，:q 退出，历史落盘）"
    else:
        notice = ""
    return _ResolvedSession(session, notice)


def _clean_user_input(text: str) -> str:
    """终端读进来的一行，先洗掉"看不见的坏字符"再进历史。

    `sys.stdin` 遇到不合法的 UTF-8 字节不报错，而是把它们换成没有字形的标记字符
    （PEP 383）。中英文输入法切换时终端可能多送半个字节，于是输入里夹了一个屏幕
    上完全看不见的字符；它跟着进历史，下一轮请求编码时才抛 `UnicodeEncodeError`。

    粘贴的文本里也可能带半个 emoji，同样是编不出去的残片，一并删掉。
    """
    return strip_unencodable(text)


def _run_interactive_loop(
    console: Console,
    options: AgentOptions,
    session_store: SessionStore,
    session: Session,
    note: str = "",
) -> None:
    """REPL：读一行（Read）→ 跑一次 run（Eval）→ 打印（Print）→ 回到读，直到 EOF/退出。

    这里唯一的会话状态是一个 `Session` 句柄，消息本身归会话层（4.14 R2）：
    UI 只在"这一轮说给谁听"的意义上引用它，不解释、不裁剪、不改写内容。
    句柄由 `_resolve_session` 交进来（可能来自 `--resume` 的磁盘），之后每次改动都
    经 `session_store.save_session()` 落盘——UI 自己不碰文件，也不决定"存哪一份"。
    """
    # 横幅只显示显式配置的模型，默认值由模型客户端决定。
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
            user_input = _clean_user_input(console.input("[bold cyan]›[/] ")).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]再见[/]")
            return

        if not user_input:
            continue
        if user_input in {":q", ":quit", "exit", "quit"}:
            if session.file_version is None:
                console.print("[dim]再见 · 未创建会话文件[/]")
            else:
                console.print(f"[dim]再见 · 会话 {session.id}[/]")
            return
        if user_input == ":reset":
            # 换一个新会话，而不是让 UI 去 clear 会话内部的 list：所有权在会话层。
            # 也**不删旧文件**：存储是只追加的，删文件等于把"可回退"这个好处丢掉。
            session = Session(id=_generate_session_id(session_store, previous_id=session.id))
            console.print(f"[dim]已换新会话 {session.id}[/]")
            continue
        if user_input == ":sessions":
            _print_sessions(console, session_store, session.id)
            continue
        if user_input in {":h", ":help", "?"}:
            console.print(_HELP)
            continue

        # 传的是句柄。失败时 `_run_session_turn` 不追加任何东西，会话自然停在上一轮。
        _run_session_turn(console, options, user_input, session, session_store)


def _run_session_turn(
    console: Console,
    options: AgentOptions,
    text: str,
    session: Session,
    session_store: SessionStore,
) -> None:
    """跑一条任务、把结果画出来、把这一轮并进会话。**异常在这里消化掉**，REPL 才能活下去。"""
    start_time = time.perf_counter()
    # 用量在这里建、也在这里用完：它不跨 run 持有状态，只是往文件里追加一行。
    run_usage = AgentRunUsage()
    # 一次 run 只有两种结论：跑完了（`result` 有值）或者没跑完（`turn_error` 有值）。
    # 失败分支**不 return**，而是记下原因走到下面同一个记账块——成功与失败只差调哪个
    # `append_*`，「写不进用量就打红字、不中断」只该写一份。
    result: AgentResult | None = None
    turn_error: BaseException | None = None
    step_count = 0
    try:
        # 在终端层创建事件和审批回调，避免 run_agent 依赖 console。
        # 每 run 各新建一个，不跨 run 复用——它们和这次 `asyncio.run()` 的循环同寿。
        result = asyncio.run(
            run_agent(
                text,
                session.messages,
                options,
                on_event=_create_stream_handler(console),
                approve=_create_shell_approver(console),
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
    except StepLimitError as error:
        console.print(f"[red]步数用尽[/]：{str(error).strip()}[dim]（--max-steps 可调）[/]")
        # 这一支最该记：它把 `--max-steps` 步的 token 全花掉了才抛出来，步数是真值。
        turn_error, step_count = error, error.steps
    except AuthError as error:
        # 放在 LLMError 之前：这一类的自救动作是"去配 key"，和其他错误完全不同。
        console.print(f"[red]鉴权失败[/]：{error}")
        if "AGENTLAB_API_KEY" not in str(error):  # 适配器自己已经说了缺 key 就别复读
            console.print(f"[dim]{_KEY_HINT}[/]")
        turn_error = error
    except McpStartupError as error:
        # required MCP server 起不来：配置问题（改 .agentlab/mcp.toml），不是实现 bug，
        # 所以不给"这是实现问题"的提示、也不留 traceback。
        console.print(f"[red]MCP 服务起不来[/]：{error}")
        turn_error = error
    except LLMError as error:
        # 类名比 message 有用：RateLimitError 等一分钟、NetworkError 查网络，动作不同。
        console.print(f"[red]{type(error).__name__}[/]：{error}")
        turn_error = error
    except Exception as error:  # noqa: BLE001 - 兜底：一次任务的未知异常不该带走整个进程
        # 上面四类覆盖不到的就是我们的 bug。留 traceback 进日志，终端只给一行，
        # 否则一次畸形响应就能让整个 REPL 退出，前面几轮的上下文全白跑。
        log.exception("任务执行失败（未预期异常）")
        console.print(f"[red]{type(error).__name__}[/]：{error}")
        console.print("[dim]这是实现问题，已跳过本次任务（-v 可看堆栈）[/]")
        turn_error = error

    elapsed_ms = int((time.perf_counter() - start_time) * 1000)
    try:
        if result is not None:
            run_usage.append_result(
                result, session_id=session.id, prompt=text, elapsed_ms=elapsed_ms
            )
        elif turn_error is not None:
            # 步数由调用方传：只有 `StepLimitError` 自带真实步数，其余几支确实不知道走了
            # 几步，给 0 并在汇总里表现为"token 是下限"。在这里 `getattr` 猜的话，
            # 真 0（第 0 步就挂）和假 0（跑了 5 步但拿不到数）会混成同一个值。
            run_usage.append_error(
                turn_error,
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
    last_user_index = max(
        message_index
        for message_index, message in enumerate(result.messages)
        if message.role == "user"
    )
    turn_messages = result.messages[last_user_index:]
    # 只追加原始消息，**不写回压缩结果**（4.14 R1）：压掉的是"这轮模型看到了什么"，
    # 而会话要留的是"双方交换过什么"。下一次 run 的入口会重新按预算压一遍。
    try:
        session_store.save_session(session, *turn_messages)
    except OSError as error:
        # store 的顺序是"先写盘、成功才更新内存"，所以失败时磁盘和内存都没有这一轮
        # ——两边一致，只是这轮对话丢了。提示一句，别让用户以为历史接上了。
        # 其他异常（编码、bug）交给上面的兜底分支。
        console.print(f"[red]历史落盘失败[/]：{error}")
    # 账在渲染之前就已经记完：渲染只是往终端打，而用量该记的是"这次运行花了多少"——
    # 即使终端是管道、`_render_run_summary` 中途断了（BrokenPipe），这笔账也已经成立。
    _render_run_summary(console, result, elapsed_ms)
