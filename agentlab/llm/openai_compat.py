"""文件 3：OpenAI 兼容适配器。

它实现文件 2 定下的 LLMClient：把 Message 列表变成 OpenAI 的 HTTP 请求，
把回来的 JSON 变成 Completion。DeepSeek / Kimi / 通义兼容模式 / vLLM /
Ollama 都能用，只要它们的接口是 OpenAI 那一套。

结构上刻意分成两半：

    _messages_to_openai / _tools_to_openai / _openai_to_completion   ← 纯转换，不联网
    OpenAIClient.complete                                        ← 只剩发请求

名字是 `_源_to_目标`，两端都写、顺序固定（源在前、目标在后）。跨协议的那一端一律用协议名，
并且只出现一次：`_messages_to_openai`（我们的消息 → OpenAI 的数组）、`_tools_to_openai`、
`_openai_to_completion`（OpenAI 的响应 → 我们的 Completion）。不写成
`messages_to_request_messages`——"messages" 说了两遍，读的人得先看一眼才知道哪个是源；
也不写成 `to_openai_xxx`——源不在名字里，方向一反过来就跟入向的两个配不成对。
2026-12-01 之前这里叫 `wire`（"线上的格式"）：私有行话，读名字的人得先知道 HTTP 行话
才猜得出来。也不用 encode/decode：那个动词只说"要变个形状"，没说变成什么。
anthropic_compat 照样能复用这套名字（`_messages_to_anthropic` / `_anthropic_to_completion`）。

因为翻译才是 bug 高发区（arguments 转义、tool_call_id 对不上、content 该是
null 却给了空串），而纯函数用普通 assert 就能测，不需要模拟网络。

不做的两件事：重试、打印。各有各的去处。流式在这里（`stream_completion()` + `_StreamAccumulator`）。
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping, Sequence

import httpx

from agentlab.core.textutil import flatten_and_clip, strip_unencodable
from agentlab.core.types import (
    Completion,
    Message,
    StopReason,
    TextBlock,
    ToolCallBlock,
    ToolDefinition,
    Usage,
)
from agentlab.llm.base import (
    AuthError,
    BadRequestError,
    LLMClient,
    NetworkError,
    ResponseFormatError,
    StreamChunk,
    _http_status_to_error,
)

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"

_PREVIEW_LIMIT = 300
"""格式错误提示里响应正文的截断长度。整页 HTML / 巨型 JSON 不该进终端。"""

# OpenAI 的 finish_reason → 我们的 StopReason。
# 查不到的（新加的、厂商自己编的）走兜底，不抛异常：多一个取值不该让整轮失败。
_FINISH_REASON: dict[str, StopReason] = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}


def _finish_reason_to_stop(finish_reason: str | None, has_call: bool) -> StopReason:
    """finish_reason → StopReason；查不到就走兜底（有工具调用当 tool_use，否则 end_turn）。

    抽出来是因为流式（stream）和非流式（_openai_to_completion）都要用同一个判断，
    散两处迟早一边改一边没改。
    """
    if finish_reason in _FINISH_REASON:
        return _FINISH_REASON[finish_reason]
    return "tool_use" if has_call else "end_turn"


# ---------------------------------------------------------------------------
# 第一半：编解码（纯函数，可单独测试）
# ---------------------------------------------------------------------------


def _messages_to_openai(messages: Sequence[Message]) -> list[dict[str, object]]:
    """Message 列表 → OpenAI 的 messages 数组。

    四种角色处理方式不同：

    - system / user：拼成一段文本
    - assistant：content 可以为 None（只有工具调用时），另外挂 tool_calls
    - tool：**一个结果一条消息**，靠 tool_call_id 与请求配对
    """
    openai_messages: list[dict[str, object]] = []

    for message in messages:
        if message.role == "tool":
            # 一条 tool 消息里理论上只有一个结果块；写成循环是为了让手工构造
            # 的多块消息也能正确展开，而不是悄悄丢掉后面几块。
            for block in message.get_tool_results():
                openai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.tool_call_id,
                        "content": strip_unencodable(block.content),
                        # is_error 在 OpenAI 协议里没有对应字段，这里丢弃；
                        # 它是给我们自己的日志和 UI 看的。
                    }
                )
            continue

        if message.role == "assistant":
            text = strip_unencodable(message.get_text())
            tool_calls = message.get_tool_calls()
            if not text and not tool_calls:
                # 提前拦，比让服务端回一个看不懂的 400 强。
                raise BadRequestError("assistant 消息既没有文本也没有工具调用，发出去必被拒")
            assistant_payload: dict[str, object] = {
                "role": "assistant",
                # 有工具调用、没有文本时必须给 None；给 "" 有些服务会报错。
                "content": text or None,
            }
            if tool_calls:
                assistant_payload["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": strip_unencodable(call.name),
                            # arguments 本来就是 JSON 字符串，**原样透传**。
                            # 再 json.dumps 一次会变成双层转义，模型收到的参数是
                            # 一个没人能解析的字符串。
                            "arguments": strip_unencodable(call.arguments) or "{}",
                        },
                    }
                    for call in tool_calls
                ]
            openai_messages.append(assistant_payload)
            continue

        openai_messages.append(
            {"role": message.role, "content": strip_unencodable(message.get_text())}
        )

    return openai_messages


def _tools_to_openai(definitions: Sequence[ToolDefinition]) -> list[dict[str, object]]:
    """ToolDefinition → OpenAI 的 tools 数组。

    ToolDefinition 的三个字段正好等于 function 对象，所以只是套两层壳。
    parameters 原样透传，不做任何解析。
    """
    return [
        {
            "type": "function",
            "function": {
                "name": definition.name,
                "description": definition.description,
                "parameters": definition.parameters,
            },
        }
        for definition in definitions
    ]


def _openai_to_usage(data: dict[str, object]) -> Usage:
    """从响应 JSON 里取 usage → `Usage`，兼容 OpenAI 和 DeepSeek 的两种缓存字段写法。

    传整份响应、而不是只传 `data["usage"]`：名字里的"源"就是那份响应，和
    `_openai_to_completion` 同一个源，读的人不用再猜"这个 dict 到哪一层为止"。
    没有 usage、或者不是 dict（老接口、代理改写），都按全 0 处理——少记一次 token
    不该让整轮回答失败。

    - OpenAI:          prompt_tokens_details.cached_tokens
    - DeepSeek:        prompt_cache_hit_tokens
    两者语义相同：命中缓存的输入 token，**已包含在** prompt_tokens 内。
    """
    usage_value = data.get("usage")
    if not isinstance(usage_value, dict):
        return Usage()

    prompt_token_details = usage_value.get("prompt_tokens_details")
    cached_input_tokens = (
        prompt_token_details.get("cached_tokens")
        if isinstance(prompt_token_details, dict)
        else None
    )
    if cached_input_tokens is None:
        cached_input_tokens = usage_value.get("prompt_cache_hit_tokens")

    return Usage(
        input_tokens=int(usage_value.get("prompt_tokens") or 0),
        output_tokens=int(usage_value.get("completion_tokens") or 0),
        cached_input_tokens=int(cached_input_tokens or 0),
    )


def _openai_to_completion(data: dict[str, object], model: str) -> Completion:
    """响应 JSON → Completion。

    这里对"结构不对"要抠得细一点：一个字段缺失就在下游变成别的错误，
    错误信息会指向错误的地方。
    """
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        response_preview = json.dumps(data, ensure_ascii=False)
        raise ResponseFormatError(
            f"响应里没有 choices：{flatten_and_clip(response_preview, _PREVIEW_LIMIT)}"
        )
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ResponseFormatError(
            f"choices[0] 不是对象：{flatten_and_clip(str(choice), _PREVIEW_LIMIT)}"
        )

    message_value = choice.get("message")
    if not isinstance(message_value, dict):
        preview = flatten_and_clip(str(message_value), _PREVIEW_LIMIT)
        raise ResponseFormatError(f"choices[0].message 缺失或不是对象：{preview}")

    blocks: list[TextBlock | ToolCallBlock] = []

    content = message_value.get("content")
    if isinstance(content, str) and content:
        # 源头就洗净：脏字符一旦进了历史，会随每一轮请求被重新编排出去，
        # 而且下一轮才在 httpx 里炸，堆栈指不回这里。
        blocks.append(TextBlock(strip_unencodable(content)))

    # 思考过程只取出来看，不进消息：DeepSeek 的 reasoner 明确拒绝回传
    # reasoning_content（400），放在 Completion 上最安全。
    reasoning: str | None = None
    for key in ("reasoning_content", "reasoning"):
        reasoning_value = message_value.get(key)
        if isinstance(reasoning_value, str) and reasoning_value:
            reasoning = strip_unencodable(reasoning_value)
            break

    tool_calls_value = message_value.get("tool_calls")
    if isinstance(tool_calls_value, list):
        for tool_call_value in tool_calls_value:
            if not isinstance(tool_call_value, dict):
                continue
            function_value = tool_call_value.get("function")
            function_value = function_value if isinstance(function_value, dict) else {}
            arguments = function_value.get("arguments")
            if isinstance(arguments, dict):
                # 少数服务直接把对象塞进来，转回字符串保持内部统一。
                arguments = json.dumps(arguments, ensure_ascii=False)
            blocks.append(
                ToolCallBlock(
                    id=str(tool_call_value.get("id") or ""),
                    name=strip_unencodable(str(function_value.get("name") or "")),
                    arguments=strip_unencodable(str(arguments or "{}")),
                )
            )

    finish_reason_value = choice.get("finish_reason")
    finish_reason = finish_reason_value if isinstance(finish_reason_value, str) else None
    # 兜底：有工具调用就当 tool_use，否则当作正常说完。只有这个判断是"猜"的。
    has_tool_call = any(isinstance(block, ToolCallBlock) for block in blocks)
    stop_reason = _finish_reason_to_stop(finish_reason, has_tool_call)

    return Completion(
        message=Message(role="assistant", content=tuple(blocks)),
        stop_reason=stop_reason,
        usage=_openai_to_usage(data),
        model=str(data.get("model") or model),
        reasoning=reasoning,
    )


class _StreamAccumulator:
    """把流式 delta 累积成一份完整消息。

    text / reasoning 是字符串拼接；tool_calls 按 index 累积——`id`、`name` 只在
    第一块出现，`arguments` 是分片、逐段追加。`finish_reason` 和 `usage` 只在
    最后一个 chunk 里，不归它管，由调用方在收尾时取。
    """

    def __init__(self) -> None:
        self._text = ""
        self._reasoning = ""
        self._tool_calls: dict[int, dict[str, str]] = {}

    def add_delta(self, delta: Mapping[str, object]) -> None:
        """并进来一块 delta。"""
        content = delta.get("content")
        if isinstance(content, str):
            self._text += content

        for key in ("reasoning_content", "reasoning"):
            value = delta.get(key)
            if isinstance(value, str):
                self._reasoning += value

        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            for call in tool_calls:
                self._add_tool_call_delta(call)

    def _add_tool_call_delta(self, tool_call_delta: object) -> None:
        if not isinstance(tool_call_delta, dict):
            return
        tool_call_index = int(tool_call_delta.get("index") or 0)
        partial_tool_call = self._tool_calls.setdefault(
            tool_call_index, {"id": "", "name": "", "arguments": ""}
        )
        call_id = tool_call_delta.get("id")
        if isinstance(call_id, str) and call_id:
            partial_tool_call["id"] = call_id
        function = tool_call_delta.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            if isinstance(name, str) and name:
                partial_tool_call["name"] = name
            arguments_fragment = function.get("arguments")
            if isinstance(arguments_fragment, str):
                partial_tool_call["arguments"] += arguments_fragment

    def build_message(self) -> Message:
        """把累积结果拼成 assistant 消息。"""
        blocks: list[TextBlock | ToolCallBlock] = []
        if self._text:
            blocks.append(TextBlock(strip_unencodable(self._text)))
        for _, call in sorted(self._tool_calls.items()):
            blocks.append(
                ToolCallBlock(
                    id=strip_unencodable(call["id"]),
                    name=strip_unencodable(call["name"]),
                    arguments=strip_unencodable(call["arguments"]) or "{}",
                )
            )
        return Message(role="assistant", content=tuple(blocks))

    @property
    def reasoning(self) -> str | None:
        return strip_unencodable(self._reasoning) or None


def _extract_sse_payload(sse_line: str) -> str | None:
    """把一行 SSE 变成 payload 字符串；不是 data 行返回 None。

    httpx 的 aiter_lines 会逐行给，SSE 每行一个事件，格式是 `data: {...}`。
    """
    if not sse_line.startswith("data:"):
        return None
    return sse_line.removeprefix("data:").strip()


# ---------------------------------------------------------------------------
# 第二半：真正的客户端
# ---------------------------------------------------------------------------


class OpenAIClient(LLMClient):
    """OpenAI 兼容服务的客户端。

    http_client 可以注入：测试时塞一个带 httpx.MockTransport 的实例，
    就能在不联网、不填 key 的情况下跑完整个 complete()。
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise AuthError("api_key 不能为空：检查 AGENTLAB_API_KEY")
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            # 自己重试会让重试器失去统一入口，这里必须关掉。
            transport=httpx.AsyncHTTPTransport(retries=0),
        )

    @classmethod
    def create_from_environment(cls) -> OpenAIClient:
        """从环境变量构造。

        只读 os.environ，**不加载 .env**：改进程环境是入口（cli.py）的事，
        库不该替调用方做这种事。
        """
        api_key = os.environ.get("AGENTLAB_API_KEY", "")
        if not api_key:
            raise AuthError("缺少 AGENTLAB_API_KEY：复制 .env.example 为 .env 并填入 key")
        return cls(
            api_key=api_key,
            base_url=os.environ.get("AGENTLAB_BASE_URL", DEFAULT_BASE_URL),
            model=os.environ.get("AGENTLAB_MODEL", DEFAULT_MODEL),
        )

    @property
    def model(self) -> str:
        return self._model

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolDefinition] = (),
    ) -> Completion:
        """发一轮对话。成功返回 Completion，失败抛 LLMError 的子类。"""
        payload: dict[str, object] = {
            "model": self._model,
            "messages": _messages_to_openai(messages),
            "stream": False,
        }
        if tools:
            # 注意是"有工具才加这个字段"：传空数组有些服务会报 400。
            payload["tools"] = _tools_to_openai(tools)

        try:
            response = await self._http_client.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
            )
        except httpx.RequestError as error:
            # from error 保留原始异常：否则堆栈断在 raise 这里，
            # 永远看不出底下是 DNS、TLS 还是读超时。
            raise NetworkError(f"连接 {self._base_url} 失败：{error}") from error

        if response.status_code != 200:
            raise _http_status_to_error(
                response.status_code,
                response.text,
                retry_after=_parse_retry_after(response),
            )

        try:
            response_data = response.json()
        except ValueError as error:
            raise ResponseFormatError(
                f"响应不是合法 JSON：{flatten_and_clip(response.text, _PREVIEW_LIMIT)}"
            ) from error
        if not isinstance(response_data, dict):
            raise ResponseFormatError(
                f"响应顶层不是对象：{flatten_and_clip(response.text, _PREVIEW_LIMIT)}"
            )

        return _openai_to_completion(response_data, self._model)

    async def stream_completion(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolDefinition] = (),
    ) -> AsyncIterator[StreamChunk]:
        """流式发一轮，逐块吐正文增量，最后吐完整 Completion。

        和 `complete` 的差别只在两处：payload 加 `stream: True` + `stream_options`，
        以及用 `http.stream(...)` 边读边解析。其余（错误分类、usage、模型名）复用同一套逻辑。
        """
        payload: dict[str, object] = {
            "model": self._model,
            "messages": _messages_to_openai(messages),
            "stream": True,
            # 不显式要的话，usage 只在最后 chunk 才给、很多服务默认干脆不给；
            # 显式 include_usage 保证结尾能算账。
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = _tools_to_openai(tools)

        try:
            async with self._http_client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
            ) as response:
                if response.status_code != 200:
                    error_body = (await response.aread()).decode("utf-8", errors="replace")
                    raise _http_status_to_error(
                        response.status_code,
                        error_body,
                        retry_after=_parse_retry_after(response),
                    )

                accumulator = _StreamAccumulator()
                finish_reason: str | None = None
                usage = Usage()
                model = self._model
                # 两个标志区分"完整收尾"和"流坏在半路"：
                # 缺 [DONE]（EOF 中断）或缺任何内容块（空流）都没有结束依据。
                saw_done = False
                received_any_choice = False

                async for sse_line in response.aiter_lines():
                    payload_text = _extract_sse_payload(sse_line)
                    if payload_text is None:
                        continue
                    if payload_text == "[DONE]":
                        saw_done = True
                        break
                    try:
                        chunk = json.loads(payload_text)
                    except ValueError as error:
                        raise ResponseFormatError(
                            f"流式块不是合法 JSON：{flatten_and_clip(payload_text, _PREVIEW_LIMIT)}"
                        ) from error
                    if not isinstance(chunk, dict):
                        continue

                    model = str(chunk.get("model") or model)

                    choices = chunk.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    received_any_choice = True
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        continue

                    delta = choice.get("delta")
                    if isinstance(delta, dict):
                        accumulator.add_delta(delta)
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            yield StreamChunk(text=text)

                    finish_reason_value = choice.get("finish_reason")
                    if isinstance(finish_reason_value, str) and finish_reason_value:
                        finish_reason = finish_reason_value

                    usage_value = chunk.get("usage")
                    if isinstance(usage_value, dict):
                        usage = _openai_to_usage(chunk)

                message = accumulator.build_message()
                has_tool_call = any(isinstance(block, ToolCallBlock) for block in message.content)
                stop_reason = _finish_reason_to_stop(finish_reason, has_tool_call)
                if not saw_done or not received_any_choice:
                    # 流坏在半路：EOF 前没等到 [DONE]，或一个内容块都没有。
                    # 宽松兜底只适用于"完整收尾但服务端没给 finish_reason"，
                    # 不适用于流本身不完整。
                    stop_reason = "incomplete"
                completion = Completion(
                    message=message,
                    stop_reason=stop_reason,
                    usage=usage,
                    model=model,
                    reasoning=accumulator.reasoning,
                )
                yield StreamChunk(completion=completion)
        except httpx.RequestError as error:
            raise NetworkError(f"连接 {self._base_url} 失败：{error}") from error

    async def aclose(self) -> None:
        """释放连接池。只关自己创建的 client，注入的不归我们管。"""
        if self._owns_http_client:
            await self._http_client.aclose()


def _parse_retry_after(response: httpx.Response) -> float | None:
    """读 Retry-After 头（秒）。读不到就是 None，让重试器自己估。"""
    try:
        return float(response.headers.get("retry-after", ""))
    except ValueError:
        return None


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "OpenAIClient",
]
