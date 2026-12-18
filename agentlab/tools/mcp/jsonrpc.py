"""JSON-RPC 请求配对、取消检查与服务端消息分发。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .errors import McpStartupError, McpToolError

log = logging.getLogger("agentlab.mcp")


@dataclass(slots=True)
class _PendingRequest:
    """一个在途请求：response 到了就 set 这个 result_future。

    result_future 里放的是整个 result dict，不放响应元数据——拿到 result 就代表
    这次往返成功，error / 超时走各自的路径。
    """

    result_future: asyncio.Future[dict[str, Any]]
    method_name: str


def _build_request(
    method_name: str, request_parameters: Mapping[str, Any], request_id: int
) -> dict[str, Any]:
    """把"调 server 的哪个方法 + 参数 + 单号"拼成一帧 JSON-RPC 请求消息。"""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method_name,
        "params": dict(request_parameters),
    }


def is_response(message: Mapping[str, Any]) -> bool:
    return "id" in message and ("result" in message or "error" in message)


def _is_request(message: Mapping[str, Any]) -> bool:
    return "id" in message and "method" in message


class JsonRpcEngine:
    """JSON-RPC 2.0 的请求/响应配对引擎：整个连接的运行态都住在这里。

    transport 不认识它，通过回调收发消息、报告断连并检查队列中的请求。
    连上后返回发送函数（交给 bind_writer），之后收到的每条消息调 on_message、
    连接断了调 on_disconnect。这样 stdio 与 HTTP 的差别被压缩到
    "怎么把一行 JSON 送出去和接回来"，配对逻辑共用一份。
    """

    def __init__(self) -> None:
        self._next_request_id = 0
        self._pending_requests: dict[int, _PendingRequest] = {}
        self._send_message: Callable[[Mapping[str, Any]], None] | None = None
        self._failure: Exception | None = None

    def bind_writer(self, send_message: Callable[[Mapping[str, Any]], None]) -> None:
        """transport 连好后注入发送函数。stdin 要等进程起来才能拿，所以不能放构造里。"""
        self._send_message = send_message
        self._failure = None  # 重新连接：上一次断连的记录作废

    def fail_pending_requests(self, error: Exception) -> None:
        """连接断裂时把全部在途请求判失败，并记住断连原因。

        result_future 可能已经 done（调用方超时取消了它）：只动没完成的，
        set_exception 对已取消的 future 会抛 InvalidStateError。
        断连原因存进 self._failure：之后的新请求直接失败，不往死连接上写。
        本方法必须幂等：transport 的多个后台任务（watch / reader）可能先后
        都报一次断连，第二次进来簿子已空、只刷新 _failure。
        """
        self._failure = error
        for pending_request in self._pending_requests.values():
            if not pending_request.result_future.done():
                pending_request.result_future.set_exception(error)
        self._pending_requests.clear()

    def drop_abandoned_request(self, request_id: int) -> bool:
        """writer 发送前调用：调用方已经放弃的请求，清出 pending 并回报 True。

        调用方超时/取消只让 result_future 变成 done，pending 表里这条记录还在
        （响应迟到时由 dispatch_message 消费）。这条消息若照样发出，server 会真的执行
        工具而模型只看到"超时"——副作用白跑一遍；清掉它，writer 跳过不发出。
        同时解决 pending 泄漏：被跳过的请求永远不会有响应来 pop 它。
        """
        pending_request = self._pending_requests.get(request_id)
        if pending_request is None or not pending_request.result_future.done():
            return False
        del self._pending_requests[request_id]
        return True

    def _raise_if_failed(self) -> None:
        """连接已断（fail_pending_requests 来过）之后，新发信一律直接失败，不往死连接上写。"""
        failure = self._failure
        if failure is not None:
            raise McpStartupError("MCP 连接已断开") from failure

    def _allocate_request_id(self) -> int:
        request_id = self._next_request_id
        self._next_request_id += 1
        return request_id

    async def send_request(
        self, method_name: str, request_parameters: Mapping[str, Any]
    ) -> dict[str, Any]:
        """发一个请求，等配对响应；error 和超时都在这层转成异常。

        超时不在这一层做：startup 有握手超时，tools/call 有工具超时，各自由
        调用方包 `asyncio.wait_for`——超时后 result_future 留在 pending 表里，等
        响应真的来了再被消费掉，不必担心悬挂（响应消息没匹配到 id 就进 `dispatch_message` 兜底）。
        """
        self._raise_if_failed()
        # writer 检查放在登记 pending 之前：transport 未连接时不该留一条
        # 永远不会有响应的脏记录（connect 流程保证 bind_writer 先发生，
        # 这里只是让错误路径也不留垃圾）。
        if self._send_message is None:
            raise RuntimeError("transport 未连接：先 bind_writer")
        request_id = self._allocate_request_id()
        result_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_requests[request_id] = _PendingRequest(
            result_future=result_future, method_name=method_name
        )
        self._send_message(_build_request(method_name, request_parameters, request_id))
        return await result_future

    def send_notification(
        self, method_name: str, request_parameters: Mapping[str, Any] | None = None
    ) -> None:
        """发一个通知：没有 id，server 不会回。`initialized` 就用它。"""
        self._raise_if_failed()
        if self._send_message is None:
            raise RuntimeError("transport 未连接：先 bind_writer")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method_name}
        if request_parameters is not None:
            message["params"] = dict(request_parameters)
        self._send_message(message)

    def dispatch_message(self, message: Mapping[str, Any]) -> None:
        """把收到的一条消息送进三岔口：响应配对 / 请求回拒 / 通知忽略。"""
        if is_response(message):
            pending_request = self._pending_requests.pop(message["id"], None)
            if pending_request is None:
                log.debug("收到没有在途请求的响应（已忽略）：id=%s", message.get("id"))
                return
            if pending_request.result_future.done():
                return  # 调用方已经超时放弃，这条迟到的响应没人要
            if "error" in message:
                pending_request.result_future.set_exception(
                    _jsonrpc_to_tool_error(pending_request.method_name, message["error"])
                )
            else:
                pending_request.result_future.set_result(message["result"])
        elif _is_request(message):
            # v1 不订阅任何服务端能力：收到请求就回"方法不存在"，不假装支持。
            if self._send_message is None:
                return  # 未接上 transport 就收到请求（正常不会发生）：忽略，不回
            self._send_message(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        else:
            log.debug("忽略通知：%s", message.get("method"))


def _jsonrpc_to_tool_error(method_name: str, error: Mapping[str, Any]) -> McpToolError:
    """把 JSON-RPC error 对象做成带方法名的 McpToolError。message 原文照搬，模型能看懂。"""
    return McpToolError(
        f"{method_name} 失败（{error.get('code', '?')}）：{error.get('message', '')}"
    )
