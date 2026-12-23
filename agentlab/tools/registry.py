"""文件 5：工具注册表。

base.py 只定了工具的**形状**，这个文件补上**从"模型说"到"真执行"之间的六道守门**：

    1. 查表     模型点名的工具存在吗？不存在就把可用清单还给它。
    2. 解析     arguments 是 JSON 字符串，先 json.loads；空串当无参数。
    3. 校验     用工具自己的 parameters（同一份 JSON Schema）验参数。
    4. 超时     工具可能卡死，超时当失败返回，而不是把主循环一起拖住。
    5. 兜异常   ToolError 原样给模型；其他异常进日志（那是我们的 bug）。
    6. 截断     超长结果砍中间，并告诉模型下一步怎么做（不是只说"被截断"）。

前五道失败**都不抛异常**，一律转成 ToolResult(is_error=True) 回给模型：
参数写错是模型能自己改的事，抛异常穿透主循环等于剥夺它自救的机会。

**这里不做权限判断，当前也没有权限层。** 曾经在这里挂过一个 `guard` 钩子，
它只拿得到 `(工具名, 原始参数串)`：要判"该不该执行"，就得猜哪个参数是路径
（加 `shell` / `http` 那天静默失效），还要自己规范化路径（`docs/../log/a.log`
折叠前前缀是 `docs/`，直接绕过）。既然两件事都做不干净，就撤掉了——
等 CLI 的交互审批落地，再决定它该长什么样（大概率是工具里的 `await approve(...)`，
而不是 registry 上的回调）。

这个文件不 import 具体工具，也不知道有哪些工具 —— 它只认 Tool 协议。
于是它可以用一个假工具（echo）完整测通，不需要文件系统、不需要网络。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from agentlab.core.types import ToolCallBlock, ToolDefinition, ToolResultBlock
from agentlab.tools.base import (
    DEFAULT_MAX_CHARS,
    OutputSink,
    Tool,
    ToolError,
    ToolResult,
    truncate_output,
)

log = logging.getLogger("agentlab.tools")

_MAX_PARALLEL_CALLS = 4

_TRUNCATED_HINT = (
    "\n\n[结果已截断] 原文 {total} 字符，这里只保留了头尾共 {kept} 字符。"
    "请改用该工具的分页参数（例如 read_file 的 offset / limit、grep 的匹配上限）"
    "缩小范围后再调用一次。"
)
"""截断时必须给出可执行的下一步。

只说"结果被截断了"，模型只会换个说法重试同一个调用，白白多花一轮 token。
"""

_HINT_RESERVE = 300
"""给提示语和截断标记预留的字符预算。

max_chars 管的是"回填给模型的这一块总共多长"，不是"正文多长"：
不让出这份额度，说好截到 24000 实际回填 24300，预算就成了摆设。
提示语实测约 100 字符，截断标记约 30，留 300 有余量；
上限只有几百字符时按一半让，别把正文压成只剩一两个字。
行对齐本身还会带来几十字符误差，见 truncate_output。
"""


class ToolRegistry:
    """工具名 → 工具实例 的表，外加执行一次调用的全过程。

    只收 name 唯一、parameters 合法的工具：这两件事都是作者级错误，
    在注册时（服务启动时）就该炸，而不是等模型点名调到它才发现。
    """

    def __init__(
        self,
        *,
        max_chars: int = DEFAULT_MAX_CHARS,
        output_sink: OutputSink | None = None,
    ) -> None:
        self._max_chars = max_chars
        # 落了盘才知道往哪儿写。不给也能跑，只是超长结果砍掉就真没了。
        self._output_sink = output_sink
        self._tools_by_name: dict[str, Tool] = {}
        # 校验器跟着工具一起建：Schema 只在注册时编译一次，调用时不再重复解析。
        self._validators_by_name: dict[str, Draft202012Validator] = {}

    # -- 注册 ---------------------------------------------------------------

    def register_tool(self, tool: Tool) -> None:
        """登记一个工具。重名、缺 name/parameters、Schema 非法都在这里失败。"""
        definition = tool.definition  # 缺 name / parameters 时在属性里抛 ValueError
        name = definition.name
        if name in self._tools_by_name:
            registered_tool_class = type(self._tools_by_name[name]).__name__
            raise ValueError(f"工具名重复：{name!r}，已被 {registered_tool_class} 占用")

        try:
            Draft202012Validator.check_schema(definition.parameters)
        except SchemaError as caught_error:
            raise ValueError(
                f"{name} 的 parameters 不是合法 JSON Schema：{caught_error.message}"
            ) from caught_error

        self._tools_by_name[name] = tool
        self._validators_by_name[name] = Draft202012Validator(definition.parameters)

    # -- 给模型看的声明 -----------------------------------------------------

    def get_tool_definitions(self) -> list[ToolDefinition]:
        """发给模型的 tools 数组。主循环每次调用都拿这份快照。"""
        return [tool.definition for tool in self._tools_by_name.values()]

    def get_tool_names(self) -> tuple[str, ...]:
        return tuple(self._tools_by_name)

    def __len__(self) -> int:
        return len(self._tools_by_name)

    def __contains__(self, name: object) -> bool:
        return name in self._tools_by_name

    # -- 执行 ---------------------------------------------------------------

    async def execute_tool_call(self, call: ToolCallBlock) -> ToolResultBlock:
        """执行一次工具调用，返回可以直接回填给模型的内容块。

        tool_call_id 用的就是 call.id —— 配对凭证必须原样传回，
        否则所有数据结构都合法，只有模型会拿着 A 的结果去推理 B。
        """
        tool_result = await self._execute_tool(call.name, call.arguments)
        return _tool_result_to_block(tool_result, call.id)

    async def execute_tool_calls(
        self, calls: Sequence[ToolCallBlock]
    ) -> tuple[ToolResultBlock, ...]:
        """连续的只读调用分批并行。写入前等待读完，写入后才开始下一批。"""
        tool_results: list[ToolResultBlock] = []
        parallel_read_calls: list[ToolCallBlock] = []

        async def execute_pending_reads() -> None:
            if parallel_read_calls:
                # gather 按传入顺序返回，即使后面的读操作先完成也不会错位。
                pending_reads = (self.execute_tool_call(call) for call in parallel_read_calls)
                tool_results.extend(await asyncio.gather(*pending_reads))
                parallel_read_calls.clear()

        for call in calls:
            tool = self._tools_by_name.get(call.name)
            if tool is not None and tool.can_run_in_parallel:
                parallel_read_calls.append(call)
                if len(parallel_read_calls) == _MAX_PARALLEL_CALLS:
                    await execute_pending_reads()
            else:
                await execute_pending_reads()
                tool_results.append(await self.execute_tool_call(call))
        await execute_pending_reads()
        return tuple(tool_results)

    async def _execute_tool(self, name: str, tool_arguments_json: str) -> ToolResult:
        # 1) 查表：模型偶尔会凭空点一个不存在的工具，把可用清单给它，它下一轮就能改。
        tool = self._tools_by_name.get(name)
        if tool is None:
            available_tool_names = "、".join(self._tools_by_name) or "（当前没有注册任何工具）"
            return ToolResult.fail(f"没有名为 {name!r} 的工具。当前可用：{available_tool_names}")

        # 2) 解析：arguments 是 JSON 字符串；部分服务在无参数时回空串，等价于 {}。
        tool_arguments, argument_error = _parse_tool_arguments(tool_arguments_json)
        if argument_error is not None:
            return ToolResult.fail(argument_error)

        # 3) 校验：用工具自己的 parameters，和发给模型的是同一份，不会漂。
        argument_error = self._validate_tool_arguments(name, tool_arguments)
        if argument_error is not None:
            return ToolResult.fail(argument_error)

        # 4) 执行 + 超时 + 5) 兜异常：三类结果分开，责任归属才看得清。
        #    权限判断不在这里，见文件开头：需要审批时由工具自己 await，不经过 registry。
        #    超时直接读工具的声明：默认值在 Tool 基类，shell 覆写成 1 小时。
        timeout_seconds = tool.tool_timeout_s
        try:
            tool_result = await asyncio.wait_for(tool.run(tool_arguments), timeout=timeout_seconds)
        except ToolError as caught_error:
            # 意料之中的坏输入，消息本身就能指导模型换条路。
            return ToolResult.fail(str(caught_error))
        except TimeoutError:
            # 超时只说明"没等到结果"，不说明"没执行"——请求可能已经送达并生效。
            # 所以文案是"结果未知 + 先确认现状"，而不是"换个方式再试"：
            # 后者会诱导模型对同一件事再执行一遍（MCP 工具尤其危险）。
            return ToolResult.fail(
                f"{name} 执行超时（超过 {timeout_seconds:g} 秒），已放弃等待。"
                "请求可能已经执行也可能没有，结果未知；请先确认现状，再决定是否重试。"
            )
        except Exception:
            # 我们的 bug：模型看了堆栈也没用，日志里留 traceback，回填一句能继续的话。
            log.exception("工具 %s 抛出未预期异常（这是实现问题，不是模型的问题）", name)
            return ToolResult.fail(
                f"{name} 内部错误，已记录日志。请换一种方式继续，不要重复同样的调用。"
            )

        # 6) 截断：仍是正常结果，只是可能不完整；truncated 供 UI 标一句。
        output_sink = self._output_sink if tool.archive_output else None
        return _truncate_tool_result(tool_result, self._max_chars, output_sink, name)

    def _validate_tool_arguments(
        self, name: str, tool_arguments: Mapping[str, object]
    ) -> str | None:
        """返回第一处错误的说明，全通过则返回 None。

        只报第一处：一次改一个，模型更容易改对；把五条错误一起塞回去，
        小模型往往会连着改错三处。
        """
        validator = self._validators_by_name[name]
        errors = sorted(validator.iter_errors(dict(tool_arguments)), key=_build_error_sort_key)
        if not errors:
            return None
        first_validation_error = errors[0]
        argument_path = (
            ".".join(str(path_segment) for path_segment in first_validation_error.absolute_path)
            or "(根)"
        )
        return f"参数不合法：{argument_path} → {first_validation_error.message}"


def _tool_result_to_block(tool_result: ToolResult, tool_call_id: str) -> ToolResultBlock:
    """原样保留调用 ID，确保模型能把结果配对到对应的工具调用。"""
    return ToolResultBlock(
        tool_call_id=tool_call_id, content=tool_result.content, is_error=tool_result.is_error
    )


def _build_error_sort_key(error: object) -> str:
    """让"报第一处"稳定：按参数路径排序，而不是依赖 schema 内部的遍历顺序。"""
    error_path = getattr(error, "absolute_path", ())
    return ".".join(str(path_segment) for path_segment in error_path)


def _parse_tool_arguments(tool_arguments_json: str) -> tuple[dict[str, object], str | None]:
    """JSON 字符串 → dict。失败时返回 (空 dict, 原因)，由调用方转成失败结果。"""
    if not tool_arguments_json.strip():
        return {}, None
    try:
        value = json.loads(tool_arguments_json)
    except json.JSONDecodeError as caught_error:
        return (
            {},
            f"arguments 不是合法 JSON（{caught_error.msg}，位置 {caught_error.pos}）："
            f"{tool_arguments_json[:200]}",
        )
    if not isinstance(value, dict):
        return (
            {},
            f"arguments 必须是 JSON 对象，收到 {type(value).__name__}：{tool_arguments_json[:200]}",
        )
    return value, None


def _truncate_tool_result(
    tool_result: ToolResult,
    max_chars: int,
    output_sink: OutputSink | None,
    name: str,
) -> ToolResult:
    """超长结果砍中间，并附一句"下一步怎么做"。

    正文额度先扣掉提示语预算：max_chars 管的是整块回填文本，
    否则"截断到 24000"实际回填 24300，预算就成了摆设。

    `tool_result.truncated` 已经为真时不再落盘：工具自己（`shell` / `fetch`）在砍的时候
    就带着自己的额度落过一次，这里再落只会多出一份内容相近、只差提示语的副本。
    """
    hint_budget_chars = min(_HINT_RESERVE, max_chars // 2)
    shortened_content, truncated = truncate_output(
        tool_result.content,
        max(1, max_chars - hint_budget_chars),
        output_sink=None if tool_result.truncated else output_sink,
        label=name,
    )
    if not truncated:
        return tool_result
    hint = _TRUNCATED_HINT.format(total=len(tool_result.content), kept=len(shortened_content))
    return ToolResult(
        content=shortened_content + hint, is_error=tool_result.is_error, truncated=True
    )


__all__ = ["ToolRegistry"]
