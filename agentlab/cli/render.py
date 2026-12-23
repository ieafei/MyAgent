"""展示：把事件流和结果画到终端，以及 shell 审批的 y/N 交互。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），拆成子包后这一半负责"展示"：
过程看事件流（第几步、要调什么工具、成了没有），结果看 `AgentResult`（回答 + 账），
用量总量看 `AgentRunSummary`。它自己不算账、不跑任务——只排版。
"""

from __future__ import annotations

import asyncio
import sys
import time

from rich.console import Console
from rich.markup import escape

from ..core.events import (
    AssistantReplied,
    Event,
    EventHandler,
    StepStarted,
    TextDelta,
    ToolCallFinished,
    ToolCallStarted,
)
from ..core.textutil import flatten_and_clip
from ..core.types import AgentResult
from ..storage import AgentRunSummary, AgentRunUsage, SessionStore
from ..tools.builtin.shell import Approver
from ..tools.command_policy import DEFAULT_POLICY_PATH, CommandPolicy

_KEY_HINT = "（检查 .env 里的 AGENTLAB_API_KEY；没有就 cp .env.example .env）"


def _create_shell_approver(console: Console) -> Approver:
    """shell 的审批：把命令原样打出来，读一个 y/N。

    每次运行新建一把锁，避免多个审批提示同时读取 stdin。
    锁的生命周期与本次 `asyncio.run()` 的事件循环一致。

    非交互输入（管道、重定向）直接拒绝：没人能回答时，安全的默认值是"不执行"。
    """
    lock = asyncio.Lock()
    is_interactive = sys.stdin.isatty()

    async def approve_shell_command(command: str, cwd: str) -> bool:
        if not is_interactive:
            console.print("[yellow]非交互输入，shell 命令已拒绝[/]")
            return False
        async with lock:
            console.print()
            console.print(
                f"[bold]即将执行[/] [dim]{escape(cwd)}$[/] {escape(command)}",
                highlight=False,
            )
            # markup=False：`[y/N]` 里的方括号会被 rich 当成样式标签吃掉，提示就只剩"允许执行吗？"
            answer = await asyncio.to_thread(console.input, "  允许执行吗？[y/N] ", markup=False)
        return answer.strip().lower() in {"y", "yes"}

    return approve_shell_command


def _create_stream_handler(console: Console) -> EventHandler:
    """把事件流画成终端上的进度行：每步一行标题，每个工具两行（要做什么 / 结果）。

    闭包持有 `console`，因为订阅者只在这一屏里活着；事件本身不知道终端存在，
    `loop` 更不知道——它只管把 `Event` 交给回调。

    为什么不画 spinner：那需要一个能后台重绘的对象（rich 的 `Live`），而事件回调
    要求立即返回，两者凑一起要多管一层生命周期。一行"第 N 步"已经能说明
    "请求发出去了、没卡死"，够用。
    """

    def render_event(event: Event) -> None:
        if isinstance(event, StepStarted):
            console.print(f"[dim]· 第 {event.step} 步[/]")
        elif isinstance(event, TextDelta):
            # 逐字冒：直接写原始文本、立即 flush。不用 console.print——它会给每段
            # 加换行，还会把文本里的 [ ] 当 rich 标记解析。
            sys.stdout.write(event.text)
            sys.stdout.flush()
        elif isinstance(event, AssistantReplied):
            # 正文已经由 TextDelta 逐字打过，这里只在工具轮补一个换行收尾，
            # 让"↳ 工具"另起一行。收工轮的换行由 _render_run_summary 补。
            if event.stop_reason != "end_turn":
                sys.stdout.write("\n")
                sys.stdout.flush()
        elif isinstance(event, ToolCallStarted):
            # escape：参数是模型给的任意文本，里面一个 [ 就会被 rich 当成标记吃掉。
            console.print(
                f"  [dim]↳[/] {escape(event.name)} "
                f"[dim]{escape(flatten_and_clip(event.arguments, 70))}[/]"
            )
        elif isinstance(event, ToolCallFinished):
            mark = "[red]✗[/]" if event.is_error else "[green]✓[/]"
            console.print(f"    {mark} {escape(event.name)} [dim]· {event.chars} 字符[/]")

    return render_event


def _render_run_summary(console: Console, agent_result: AgentResult, latency_ms: int) -> None:
    """收尾：账。

    最终回答已经由 `TextDelta` 逐字打过（打字机效果），这里不再用 Markdown 重画——
    重画会重复。只补空行收尾、打账。
    """
    console.print()  # 关闭打字机那一行
    if not agent_result.last_llm_text.strip():
        # 只有真的一字没流才打这句（比如全程只调工具、没给最终回答）。
        console.print("[dim]（这一轮模型没有给出最终回答）[/]")

    console.print()
    console.print(
        f"[dim]{agent_result.steps} 步 · in {agent_result.usage.input_tokens} / "
        f"out {agent_result.usage.output_tokens} · 缓存 {agent_result.usage.cached_input_tokens} · "
        f"{latency_ms}ms · {agent_result.model or '未知模型'}[/]"
    )


def _print_stats(console: Console) -> None:
    """打印用量总量。只排版，不计算——聚合全在 `AgentRunSummary` 里，那份算术可以脱离终端验。

    空用量不打印一串 0：`0 次运行 · 平均 0 步` 看着像坏了，实际是"还没跑过"。
    """
    run_usage = AgentRunUsage()
    summary = run_usage.get_overall_summary()
    if not summary.run_count:
        console.print(f"[dim]用量还是空的（{run_usage.path}）：跑一条任务就会记一笔[/]")
        return
    _print_summary(console, summary, session_location=str(run_usage.path))


def _print_session_stats(console: Console, session_id: str) -> None:
    """只打印一个会话的账。和"全部"分开，是因为两种情况的空值该说两句不同的话。"""
    run_usage = AgentRunUsage()
    summary = run_usage.get_session_summary(session_id)
    if not summary.run_count:
        console.print(f"[dim]会话 {escape(session_id)} 在用量里还没有记录（{run_usage.path}）[/]")
        return
    _print_summary(console, summary, session_location=f"会话 {escape(session_id)}")


def _print_summary(console: Console, summary: AgentRunSummary, *, session_location: str) -> None:
    """两行：跑了多少次、花了多少。`where` 说明这份汇总是"哪儿的"。"""
    console.print(
        f"{summary.run_count} 次运行 · 成功 {summary.success_count} / "
        f"失败 {summary.failure_count} · [dim]{session_location}[/]"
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


def _print_policy_check(console: Console, command: str) -> None:
    """离线看一条命令会被怎么判（allow / prompt / forbidden），供写规则时自测。"""
    command_policy = CommandPolicy.load_policy()
    decision, reason = command_policy.evaluate_command(command)
    label = {
        "allow": "[green]allow[/]",
        "prompt": "[yellow]prompt[/]",
        "forbidden": "[red]forbidden[/]",
    }[decision]
    console.print(f"[bold]{escape(command)}[/] → {label}")
    if reason:
        console.print(f"  [dim]{escape(reason)}[/]")
    console.print(f"[dim]规则文件：{DEFAULT_POLICY_PATH}[/]")


def _confirm_delete(console: Console, session_id: str) -> bool:
    """`--delete` 的确认：对齐 codex 的 `codex delete` 交互。

    提示写 stderr（结果消息走 stdout，管道里不会混进提示），问 `Continue? [y/N]`，
    只有 y / yes 才删。调用方保证终端是交互的——非交互输入没有确认通道，
    `_run_session_action` 在调它之前就拒掉了（对齐 codex：无 tty 又无 --force 是
    错误，不是取消）。
    """
    prompt_console = Console(stderr=True, highlight=False)
    prompt_console.print(f"[bold]永久删除会话 {escape(session_id)}？[/]（不可恢复）")
    answer = console.input("继续吗？[y/N] ", markup=False)
    return answer.strip().lower() in {"y", "yes"}


def _print_sessions(
    console: Console, session_store: SessionStore, current_session_id: str | None = None
) -> None:
    """列出磁盘上的会话：活动区最近更新的在前，归档区另起一段；`current_session_id` 用 `*` 标出。

    分别读回活动会话和归档会话，再统计消息条数。直接数文件行数会有偏差。
    读回时会按 `max_messages` 裁剪，所以显示的是"下次 `--resume` 真能接上多少条"，
    那才是用户关心的数字。每行的标题取 `session.preview`（文件里第一条有文本的
    user 消息），`flatten_and_clip` 压平换行并截到 24 字符（中文一字两列，30 会把
    条数挤到终端折行）——id 只说明"什么时候
    开的"，标题才说明"聊了什么"。归档段只在该区非空时出现，给 `--unarchive <id>`
    提供 id。
    """
    active_session_ids = session_store.get_active_session_ids()
    archived_session_ids = session_store.get_archived_session_ids()
    if not active_session_ids and not archived_session_ids:
        console.print(f"[dim]还没有会话（目录 {session_store.directory}）[/]")
        return
    console.print(
        f"[dim]{len(active_session_ids)} 个会话（最近更新的在前）· {session_store.directory}[/]"
    )
    for session_id in active_session_ids:
        try:
            session = session_store.open_session(session_id, create_if_missing=False)
        except OSError as error:
            console.print(f"  [yellow]{escape(str(error))}[/]")
            continue
        mark = "[bold cyan]*[/] " if session_id == current_session_id else "  "
        update_time = time.strftime("%m-%d %H:%M", time.localtime(session.updated_at))
        preview_text = flatten_and_clip(session.preview, 24)
        title = f" {escape(preview_text)}" if preview_text else ""
        console.print(
            f"{mark}[bold]{escape(session_id)}[/]{title} "
            f"[dim]{len(session.messages)} 条 · {update_time}[/]"
        )
    if archived_session_ids:
        archive_directory = session_store.directory / "archived"
        console.print(
            f"[dim]{len(archived_session_ids)} 个已归档 · 用 --unarchive <id> 恢复"
            f" · {archive_directory}[/]"
        )
        for session_id in archived_session_ids:
            try:
                session = session_store.open_archived_session(session_id)
            except OSError as error:
                console.print(f"  [yellow]{escape(str(error))}[/]")
                continue
            update_time = time.strftime("%m-%d %H:%M", time.localtime(session.updated_at))
            preview_text = flatten_and_clip(session.preview, 24)
            title = f" {escape(preview_text)}" if preview_text else ""
            console.print(
                f"  [dim]{escape(session_id)}[/]{title}"
                f"[dim] · {len(session.messages)} 条 · {update_time}[/]"
            )
