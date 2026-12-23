"""单个 MCP 服务的协议交互。握手和工具发现属于启动阶段，工具调用属于运行阶段。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from .errors import ConnectionLost, McpStartupError, McpToolError
from .jsonrpc import JsonRpcEngine
from .transport import HttpTransport, StdioTransport

PROTOCOL_VERSION = "2025-03-26"
"""我们宣告支持的协议版本。server 回 2025-03-26 / 2024-11-05 都算协商成功。"""

CLIENT_NAME = "agentlab"
CLIENT_VERSION = "0.8.0"

_ACCEPTED_PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2024-11-05"})


class McpClient:
    """一个已连接的 MCP server：initialize → tools/list → tools/call。

    握手与调用流程跟 codex 对齐：initialize 握手（带超时）→ 发 `notifications/initialized`
    → `tools/list` 拉工具 → 之后任意次 `tools/call`。每次 run 连接一次、用完断开，
    不跨 run 保持长连接。
    """

    def __init__(self, transport: StdioTransport | HttpTransport) -> None:
        self._rpc_engine = JsonRpcEngine()
        self._transport = transport

    async def open_connection(self, *, startup_timeout: float = 10.0) -> dict[str, Any]:
        """连接 + 握手，返回 server 的 initialize result（serverInfo/capabilities 等）。

        startup_timeout 是握手超时，由 config 的 startup_timeout_sec 注入；
        tools/list 之后就算就绪。握手失败（超时 / 版本不匹配 / 中途断连）会
        先把 transport 关掉再抛 McpStartupError，不留半开的进程 / 连接，之后
        同一实例可以安全地再次 open_connection（重试）。
        """
        send_message = await self._transport.open_connection(
            on_message=self._rpc_engine.dispatch_message,
            on_disconnect=self._rpc_engine.fail_pending_requests,
            should_send=lambda request_id: not self._rpc_engine.drop_abandoned_request(request_id),
        )
        self._rpc_engine.bind_writer(send_message)
        # initialize 请求带 protocolVersion；server 会回它实际使用的版本。
        try:
            initialize_result = await asyncio.wait_for(
                self._rpc_engine.send_request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
                    },
                ),
                timeout=startup_timeout,
            )
        except TimeoutError as caught_error:
            await self._transport.close_connection()
            raise McpStartupError(
                f"initialize 握手超时（超过 {startup_timeout:g} 秒）"
            ) from caught_error
        except ConnectionLost as caught_error:
            await self._transport.close_connection()
            raise McpStartupError(f"initialize 期间连接中断：{caught_error}") from caught_error
        server_version = initialize_result.get("protocolVersion")
        if server_version not in _ACCEPTED_PROTOCOL_VERSIONS:
            await self._transport.close_connection()
            raise McpStartupError(
                f"协议版本不匹配：server 用 {server_version!r}，我们只支持 "
                f"{sorted(_ACCEPTED_PROTOCOL_VERSIONS)}"
            )
        # initialized 是通知不是请求：很多 server 在收到它之前不会处理 tools/list。
        self._rpc_engine.send_notification("notifications/initialized")
        return initialize_result

    async def list_tools(self, *, startup_timeout: float = 10.0) -> list[dict[str, Any]]:
        """拉工具列表，返回 MCP 原样的 tools 数组（name/description/inputSchema）。

        超时 / 中途断连都算"这个 server 发现不了工具"（server 级），抛
        McpStartupError；失败后连接是否可信由上层决定要不要 close_connection。
        """
        try:
            list_tools_response = await asyncio.wait_for(
                self._rpc_engine.send_request("tools/list", {}), timeout=startup_timeout
            )
        except TimeoutError as caught_error:
            raise McpStartupError(
                f"tools/list 超时（超过 {startup_timeout:g} 秒）"
            ) from caught_error
        except ConnectionLost as caught_error:
            raise McpStartupError(f"tools/list 期间连接中断：{caught_error}") from caught_error
        return list(list_tools_response.get("tools", []))

    async def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """调一个工具，返回 MCP 原样的 result（content 列表 + isError）。

        isError 是**结果的一部分**不是异常：工具说"这事没成"，模型需要看到它。
        JSON-RPC 层的错误（方法不存在、参数序列化失败）才抛 McpToolError。
        调用中途连接断了也是"这一次没成"（McpToolError）：模型可以换路，
        而不是把 server 级失败甩给上层编排。
        """
        request_parameters: dict[str, Any] = {"name": name, "arguments": dict(arguments)}
        try:
            return await self._rpc_engine.send_request("tools/call", request_parameters)
        except ConnectionLost as caught_error:
            raise McpToolError(f"连接中断：{caught_error}") from caught_error

    async def close_connection(self) -> None:
        await self._transport.close_connection()
