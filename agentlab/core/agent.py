"""文件 7：agent 主循环。

前面六个文件各管一段：`types.py` 定数据、`llm/` 管说话、`tools/` 管做事。
这个文件把它们串起来，回答唯一的那个问题——**模型回来之后，然后呢？**

一轮循环只做四件事：

1. 按预算整理对话，带工具清单发给模型（`stream_completion`，逐字吐正文增量）；
2. 看 `stop_reason` 决定下一步：只有 `tool_use` 才执行工具，其余一律收工；
3. 把这一轮的调用交给注册表按读写顺序调度（`execute_tool_calls`）；
4. 把结果按 `tool_call_id` 配成 `role=tool` 消息追加进对话，回到第 1 步。

两条执行边界，写在循环里而不是文档里：

- **只有 `tool_use` 才执行工具。** 截断（`max_tokens`）、拒答（`refusal`）、
  正常收工（`end_turn`）即使带着调用块也不执行——被截断的 arguments 不完整，
  矛盾组合不可信。带调用块的这类消息入历史时丢掉调用块，否则 assistant(tool_calls)
  后面没有 tool 结果就是非法历史。
- **最后一步不再执行工具。** 步数用尽而模型还要工具，拒绝本批并抛
  `StepLimitError`——执行了却落不了盘，等于白干还到处查不到。

返回本轮原始轨迹。采用交接摘要时，另交给会话一份压缩后的活动历史。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace

from ..llm.base import LLMClient, LLMError, ResponseFormatError
from ..tools.registry import ToolRegistry
from .context import DEFAULT_BUDGET_TOKENS, compact_messages, estimate_message_tokens, plan_summary
from .events import (
    AssistantReplied,
    Event,
    EventHandler,
    StepStarted,
    TextDelta,
    ToolCallFinished,
    ToolCallStarted,
)
from .textutil import flatten_and_clip
from .types import (
    AgentResult,
    Completion,
    Message,
    TextBlock,
    ToolCallBlock,
    ToolDefinition,
    ToolResultBlock,
    Usage,
)

log = logging.getLogger("agentlab.loop")

_THINK_LIMIT = 300
"""日志里思考的截断长度。全文在 Completion.reasoning，日志只要够定位。"""

_TOOLS_LIMIT = 120
"""日志里工具名列表的截断长度。并行调 10 个工具也不会把一行撑爆。"""

_MAX_SUMMARY_ATTEMPTS_PER_STEP = 3
"""限制每次主模型请求前的额外调用。只有采用了更短的摘要才继续。"""


class StepLimitError(RuntimeError):
    """步数用完而模型还在要工具，本批工具**没有执行**。

    宁可报错也不静默返回半成品：调用方看到异常才知道"任务没完成"。
    最后一批调用被拒绝而不是执行——执行了却没有历史、没有账，等于白干还查不到。
    真正要防的不是模型笨，而是它在两个工具之间来回试探、每轮都以为有进展——
    这正是用量失控的典型形状。
    """

    def __init__(self, steps: int, last_message: Message | None = None) -> None:
        super().__init__(f"达到最大步数 {steps}，模型仍在调用工具")
        self.steps = steps
        self.last_message = last_message


@dataclass(slots=True)
class Agent:
    """主循环协调模型推理与工具执行。

    它自己不碰 HTTP、不碰文件系统：调模型走 `llm_client`，执行工具走 `tool_registry`。
    唯一属于它的逻辑就是**流程**：什么时候继续、什么时候收工、步数够不够。
    """

    llm_client: LLMClient
    tool_registry: ToolRegistry
    system_prompt: str | None = None
    max_steps: int = 10
    max_context_tokens: int = DEFAULT_BUDGET_TOKENS

    async def run(
        self,
        user_input: str,
        history: Sequence[Message] = (),
        on_event: EventHandler | None = None,
    ) -> AgentResult:
        """跑一次任务。`history` 是之前几轮的消息，`None`/空表示从零开始。

        每步请求前检查预算。历史可以滚动交接，本次请求裁掉的正文下次仍可用来做摘要。

        `on_event` 是过程中的**通知**（见 `events.py`）：不传就一点额外开销都没有，
        传了也不改变任何返回值——`AgentResult` 仍然是唯一的权威结果，事件只是让人
        在等待期间看得见进度。
        """
        run_messages = self._build_initial_messages(user_input, history)
        # 入场历史可能已经压缩。本轮原始消息与包含新摘要的活动历史分别积累。
        working_messages = list(run_messages)
        # 工具清单在整个任务期间不变，循环外取一次即可；
        # 每轮都调 get_tool_definitions() 会白白重建一遍 Schema。
        tool_definitions = self.tool_registry.get_tool_definitions()
        total_usage = Usage()
        last_reasoning: str | None = None
        last_model = ""

        for step in range(1, self.max_steps + 1):
            _emit_event(on_event, StepStarted(step=step))
            total_usage += await self._summarize_history(working_messages)
            trim_result = compact_messages(working_messages, max_tokens=self.max_context_tokens)
            if trim_result.has_changes:
                log.info(
                    "[ctx] step=%d %d→%d tokens（压缩 %d 条工具结果，丢弃 %d 条消息）",
                    step,
                    trim_result.before_tokens,
                    trim_result.after_tokens,
                    trim_result.squeezed,
                    trim_result.dropped,
                )
            start_time = time.perf_counter()
            completion = await self._stream_completion(
                trim_result.messages, tool_definitions, on_event=on_event, step=step
            )
            elapsed_ms = int((time.perf_counter() - start_time) * 1000)
            total_usage = total_usage + completion.usage
            last_reasoning = completion.reasoning
            last_model = completion.model

            tool_calls = completion.message.get_tool_calls()
            if completion.reasoning:
                log.info(
                    "[think] step=%d %s",
                    step,
                    flatten_and_clip(completion.reasoning, _THINK_LIMIT),
                )
            # 工具轮连工具名一起打：排查"它到底调了什么"时不用回头翻轨迹。
            # 收工轮没有工具，打 "-" 占位，各行列数一致才好扫。
            tool_names = ",".join(call.name for call in tool_calls) or "-"
            log.info(
                "[loop] step=%d stop=%s tools=%s in=%d out=%d cached=%d %dms",
                step,
                completion.stop_reason,
                flatten_and_clip(tool_names, _TOOLS_LIMIT),
                completion.usage.input_tokens,
                completion.usage.output_tokens,
                completion.usage.cached_input_tokens,
                elapsed_ms,
            )

            # 两条执行边界在 append 之前就位：不完整的响应、坏的调用 ID 都不进历史，
            # 也不执行工具——模型花了钱，但没有东西能安全落盘。
            if completion.stop_reason == "incomplete":
                raise ResponseFormatError(
                    "模型响应不完整（流中断或没有结束依据）：本轮没有执行任何工具，历史保持原样。"
                )
            call_ids = [call.id for call in tool_calls]
            if any(not call_id for call_id in call_ids) or len(set(call_ids)) != len(call_ids):
                raise ResponseFormatError(
                    "工具调用的 id 为空或重复：无法把结果配对回模型，本轮已放弃。"
                )

            reply_text = completion.message.get_text()
            # 先入历史再判断：收工时 run_messages 里也带着最后一条 assistant，
            # 否则轨迹缺尾巴，回放时看不出来模型最后说了什么。
            # 收工轮却带调用块（矛盾组合 / 截断）时，丢掉调用块只留文本——
            # assistant(tool_calls) 后面没有 tool 结果就是非法历史，下次请求直接 400。
            assistant_message = completion.message
            if tool_calls and completion.stop_reason != "tool_use":
                assistant_message = replace(
                    completion.message,
                    content=tuple(
                        block
                        for block in completion.message.content
                        if not isinstance(block, ToolCallBlock)
                    ),
                )
            run_messages.append(assistant_message)
            working_messages.append(assistant_message)

            # 事件放在"已入历史"之后发：UI 看到的顺序必须和会话里记的顺序一致，
            # 将来用事件重放排查时才不会出现"屏幕上先有、历史里后到"。
            _emit_event(
                on_event,
                AssistantReplied(
                    step=step,
                    text=reply_text,
                    stop_reason=completion.stop_reason,
                    usage=completion.usage,
                    model=completion.model,
                    elapsed_ms=elapsed_ms,
                    reasoning=completion.reasoning,
                ),
            )

            # 只有 tool_use 才执行工具。其余停止原因（end_turn / max_tokens /
            # refusal）一律收工：截断的 arguments 不完整，矛盾组合不可信。
            if completion.stop_reason != "tool_use":
                # 只有采用了摘要才更新活动历史。本次请求的临时裁剪不会进入会话。
                compacted_history = None
                if working_messages != run_messages:
                    compacted_history = tuple(
                        message for message in working_messages if message.role != "system"
                    )
                return AgentResult(
                    last_llm_text=reply_text,
                    messages=tuple(run_messages),
                    compacted_history=compacted_history,
                    usage=total_usage,
                    steps=step,
                    stop_reason=completion.stop_reason,
                    model=last_model,
                    reasoning=last_reasoning,
                )

            # 已到最后一步：拒绝本批，保留已知用量。执行了却落不了盘，等于白干还查不到。
            if step == self.max_steps:
                raise StepLimitError(self.max_steps, run_messages[-1] if run_messages else None)

            # 先按模型给出的顺序展示整批调用计划。注册表负责决定哪些读取可以并行，
            # 整批结束后再按原顺序展示结果。
            for call in tool_calls:
                _emit_event(
                    on_event,
                    ToolCallStarted(
                        step=step,
                        call_id=call.id,
                        name=call.name,
                        arguments=call.arguments,
                    ),
                )
            tool_results = await self.tool_registry.execute_tool_calls(tool_calls)
            tool_names_by_id = {call.id: call.name for call in tool_calls}
            for block in tool_results:
                _emit_event(
                    on_event,
                    ToolCallFinished(
                        step=step,
                        call_id=block.tool_call_id,
                        name=tool_names_by_id.get(block.tool_call_id, "?"),
                        chars=len(block.content),
                        is_error=block.is_error,
                    ),
                )
            tool_messages = _tool_results_to_messages(tool_results)
            run_messages.extend(tool_messages)
            working_messages.extend(tool_messages)

        raise StepLimitError(self.max_steps, run_messages[-1] if run_messages else None)

    async def _summarize_history(self, working_messages: list[Message]) -> Usage:
        """每次交接后重新检查预算。无法继续时，保留已采用的摘要并交给本地裁剪。"""
        summary_usage = Usage()
        for _ in range(_MAX_SUMMARY_ATTEMPTS_PER_STEP):
            # 替换区间会改变后续下标。重新规划也会在消息已放得下时及时停止。
            window = plan_summary(working_messages, self.max_context_tokens)
            if window is None:
                break
            try:
                summary_response = await self.llm_client.complete(window.prompt)
            except LLMError as error:
                log.warning("[ctx] 摘要失败，使用本地裁剪：%s", error)
                break

            # 未采用的响应也已产生用量。
            summary_usage += summary_response.usage
            summary_text = summary_response.message.get_text().strip()
            if (
                summary_response.stop_reason != "end_turn"
                or not summary_text
                or summary_response.message.get_tool_calls()
            ):
                break
            summary_message = Message(
                role="assistant",
                content=(TextBlock("【历史交接摘要，仅作参考】\n" + summary_text),),
                is_summary=True,
            )
            window_tokens = estimate_message_tokens(working_messages[window.start : window.end])
            summary_tokens = estimate_message_tokens([summary_message])
            if summary_tokens >= window_tokens:
                break
            working_messages[window.start : window.end] = [summary_message]
            log.info("[ctx] 交接摘要 %d→%d tokens", window_tokens, summary_tokens)
        return summary_usage

    async def _stream_completion(
        self,
        messages: Sequence[Message],
        tool_definitions: Sequence[ToolDefinition],
        *,
        on_event: EventHandler | None,
        step: int,
    ) -> Completion:
        """流式调一次模型：正文增量边走边交给 on_event，最后返回完整 Completion。

        用 stream_completion() 而非 complete()：真客户端逐字吐，假客户端（只实现 complete）会
        退化成"只吐一个最终 chunk"，所以这里不需要分支。
        """
        completion: Completion | None = None
        async for chunk in self.llm_client.stream_completion(messages, tools=tool_definitions):
            if chunk.text:
                _emit_event(on_event, TextDelta(step=step, text=chunk.text))
            if chunk.completion is not None:
                completion = chunk.completion
        # stream_completion() 约定最后一个分块携带完整结果。
        assert completion is not None
        return completion

    def _build_initial_messages(
        self, user_input: str, history: Sequence[Message] = ()
    ) -> list[Message]:
        """组装本轮入场时的消息：历史 + （必要时）system + 本轮 user。

        `list(history)` 先拷一份：调用方传进来的可能是 session 里的 list，
        直接 append 会改到别人的状态。
        """
        messages = list(history)
        # 正常续聊时用本轮生成的 system。调用方已提供 system 时避免重复插入。
        if self.system_prompt and not any(message.role == "system" for message in messages):
            messages.insert(0, Message.create_system_message(self.system_prompt))
        messages.append(Message.create_user_message(user_input))
        return messages


def _tool_results_to_messages(tool_results: Sequence[ToolResultBlock]) -> tuple[Message, ...]:
    """每个工具调用对应一条消息，按调用顺序一起加入历史。"""
    return tuple(Message.create_tool_message(tool_result) for tool_result in tool_results)


def _emit_event(on_event: EventHandler | None, event: Event) -> None:
    """把事件交给订阅者；订阅者抛错只记日志，不打断任务。

    为什么吞异常：画不出来是 UI 的事，任务本身已经跑完、钱已经花了，不能因为一行
    print 失败就丢掉结果。吞掉但记日志，至少不是静默——这也是本仓库对"回调"的一贯
    态度：回调可以坏，主流程不能跟着坏。
    """
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:  # noqa: BLE001 - 订阅者的任何错都不该冒泡进主循环
        log.warning("[event] 订阅者抛错，已忽略（任务继续）", exc_info=True)


__all__ = ["Agent", "StepLimitError"]
