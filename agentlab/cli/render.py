"""展示：把事件流和结果画到终端，以及 shell 审批的 y/N 交互。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），拆成子包后这一半负责"展示"：
过程看事件流（第几步、要调什么工具、成了没有），结果看 `AgentResult`（回答 + 账），
用量总量看 `AgentRunSummary`。它自己不算账、不跑任务——只排版。
"""

from __future__ import annotations

import asyncio
import sys

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from ..core.events import (
    AssistantReplied,
    Event,
    EventHandler,
    StepStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from ..storage import AgentRunUsage, AgentRunSummary
from ..core.textutil import flatten_and_clip
from ..tools.builtin.shell import Approver
from ..core.types import AgentResult

_KEY_HINT = "（检查 .env 里的 AGENTLAB_API_KEY；没有就 cp .env.example .env）"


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
                console.print(f"  [dim]{escape(flatten_and_clip(event.text, 120))}[/]")
        elif isinstance(event, ToolCallStarted):
            # escape：参数是模型给的任意文本，里面一个 [ 就会被 rich 当成标记吃掉。
            console.print(
                f"  [dim]↳[/] {escape(event.name)} "
                f"[dim]{escape(flatten_and_clip(event.arguments, 70))}[/]"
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


def _print_stats(console: Console) -> None:
    """打印用量总量。只排版，不计算——聚合全在 `AgentRunSummary` 里，那份算术可以脱离终端验。

    空用量不打印一串 0：`0 次运行 · 平均 0 步` 看着像坏了，实际是"还没跑过"。
    """
    run_usage = AgentRunUsage()
    summary = run_usage.summary()
    if not summary.run_count:
        console.print(f"[dim]用量还是空的（{run_usage.path}）：跑一条任务就会记一笔[/]")
        return
    _print_summary(console, summary, where=str(run_usage.path))


def _print_session_stats(console: Console, session_id: str) -> None:
    """只打印一个会话的账。和"全部"分开，是因为两种情况的空值该说两句不同的话。"""
    run_usage = AgentRunUsage()
    summary = run_usage.summary_of_session(session_id)
    if not summary.run_count:
        console.print(f"[dim]会话 {escape(session_id)} 在用量里还没有记录（{run_usage.path}）[/]")
        return
    _print_summary(console, summary, where=f"会话 {escape(session_id)}")


def _print_summary(console: Console, summary: AgentRunSummary, *, where: str) -> None:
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
