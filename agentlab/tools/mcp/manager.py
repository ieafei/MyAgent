"""管理一次任务中的 MCP 连接，将远端工具适配为本地 Tool。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any

from ..base import Tool, ToolResult
from .client import McpClient
from .config import McpServerConfig
from .errors import McpStartupError, McpToolError
from .transport import HttpTransport, StdioTransport

log = logging.getLogger("agentlab.tools.mcp")


_SAFE_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


class McpManager:
    """一批 MCP server 的启动编排：load_tools 逐个连接、适配工具，close_connections 全部关掉。

    `load_tools` 只做两件事的编排——连、转（适配成 McpTool）；注册进 ToolRegistry
    是调用方（assemble）的事——manager 在 tools/ 层，不该依赖编排层的注册表。
    起不来的按 required/optional 处置。`close_connections` 幂等：load_tools 失败时 assemble
    的 finally 会再来一遍。
    """

    def __init__(self, server_configs: Sequence[McpServerConfig]) -> None:
        self._server_configs = tuple(server_configs)
        self._mcp_clients: list[McpClient] = []

    async def load_tools(self) -> tuple[McpTool, ...]:
        """连上全部 server，把它们声明的工具适配成 McpTool 交回来。

        "加载"是调用方的视角：这个方法的产物是工具清单，连接只是手段。
        required 失败抛 McpStartupError。
        """
        tools: list[McpTool] = []
        for config in self._server_configs:
            tools.extend(await self._connect_and_load_tools(config))
        log.info(
            "[mcp] 已适配 %d 个工具（%d/%d 个 server 连上）",
            len(tools),
            len(self._mcp_clients),
            len(self._server_configs),
        )
        return tuple(tools)

    async def _connect_and_load_tools(self, config: McpServerConfig) -> list[McpTool]:
        mcp_client = McpClient(self._create_transport(config))
        try:
            await mcp_client.open_connection(startup_timeout=config.startup_timeout_sec)
            tool_declarations = await mcp_client.list_tools(
                startup_timeout=config.startup_timeout_sec
            )
        except McpStartupError as caught_error:
            # 握手失败时客户端已关闭传输层，这里也覆盖工具发现失败的情况。
            await mcp_client.close_connection()
            if config.required:
                raise McpStartupError(
                    f"required MCP server {config.name!r} 起不来：{caught_error}"
                ) from caught_error
            log.warning("[mcp] 跳过 optional server %r：%s", config.name, caught_error)
            return []
        self._mcp_clients.append(mcp_client)
        tools: list[McpTool] = []
        for tool_declaration in tool_declarations:
            tool = _declaration_to_mcp_tool(config, mcp_client, tool_declaration)
            if tool is not None:
                tools.append(tool)
        return tools

    @staticmethod
    def _create_transport(config: McpServerConfig) -> StdioTransport | HttpTransport:
        if config.is_stdio:
            return StdioTransport(
                command=config.command or "",
                command_arguments=list(config.command_arguments),
                env=dict(config.env),
                cwd=config.cwd,
            )
        bearer_token = None
        if config.bearer_token_env_var:
            bearer_token = os.environ.get(config.bearer_token_env_var)
            if not bearer_token:
                log.warning(
                    "[mcp] server %r 配置了 bearer_token_env_var=%r 但环境变量未设置",
                    config.name,
                    config.bearer_token_env_var,
                )
        return HttpTransport(
            url=config.url or "",
            http_headers=dict(config.http_headers),
            bearer_token=bearer_token,
        )

    async def close_connections(self) -> None:
        """关掉所有活着的连接。幂等：关过的列表清空，再调就是空操作。"""
        if not self._mcp_clients:
            return
        await asyncio.gather(
            *(mcp_client.close_connection() for mcp_client in self._mcp_clients),
            return_exceptions=True,
        )
        self._mcp_clients.clear()


def _declaration_to_mcp_tool(
    config: McpServerConfig, mcp_client: McpClient, tool_declaration: Mapping[str, Any]
) -> McpTool | None:
    """一条 MCP 工具声明 → McpTool；缺 name 或缺 inputSchema 时跳过（警告）。"""
    remote_name = tool_declaration.get("name")
    if not isinstance(remote_name, str) or not remote_name:
        log.warning("[mcp] server %r 的一个工具缺 name，已跳过", config.name)
        return None
    input_schema = tool_declaration.get("inputSchema")
    if not isinstance(input_schema, Mapping):
        log.warning("[mcp] 工具 %s 缺 inputSchema，已跳过", remote_name)
        return None
    description = tool_declaration.get("description", "")
    if not isinstance(description, str):
        description = ""
    return McpTool(
        server_name=config.name,
        remote_name=remote_name,
        description=description,
        input_schema=input_schema,
        mcp_client=mcp_client,
        tool_timeout_s=config.tool_timeout_s,
    )


class McpTool(Tool):
    """一个 MCP 工具，适配成 agentlab 的 Tool 协议。

    `name`（模型看到的名字）是合成名 `mcp__<server>__<tool>`；`_remote_name`
    是 server 认识的原名，调用时原样传回——回程不拆字符串。
    """

    def __init__(
        self,
        *,
        server_name: str,
        remote_name: str,
        description: str,
        input_schema: Mapping[str, Any],
        mcp_client: McpClient,
        tool_timeout_s: float,
    ) -> None:
        self.name = f"mcp__{_sanitize_name_part(server_name)}__{_sanitize_name_part(remote_name)}"
        self.description = description or f"来自 MCP 服务 {server_name} 的工具。"
        self.parameters = _normalize_input_schema(input_schema)
        self.tool_timeout_s = tool_timeout_s
        self._server_name = server_name
        self._remote_name = remote_name
        self._mcp_client = mcp_client

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        try:
            mcp_result = await self._mcp_client.call_tool(self._remote_name, dict(tool_arguments))
        except McpToolError as caught_error:
            # 这一次调用没成（协议错误 / 连接中途断）：消息原文给模型，它自己换路。
            return ToolResult.fail(str(caught_error))
        return _mcp_to_tool_result(mcp_result)


def _sanitize_name_part(part: str) -> str:
    """工具名只留 OpenAI 允许的字符（字母数字下划线连字符），其余换成 `_`。

    server 名来自 TOML 键、工具名来自远端 server，都可能带空格或点；不洗的话
    名字进不了 function 声明，模型一点名就 400。
    """
    return "".join(character if character in _SAFE_NAME_CHARS else "_" for character in part)


def _normalize_input_schema(input_schema: Mapping[str, Any]) -> dict[str, Any]:
    """补上 OpenAI 函数声明的硬性要求：`type: object` + `properties` 对象。"""
    schema = dict(input_schema)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def _mcp_to_tool_result(mcp_result: Mapping[str, Any]) -> ToolResult:
    """MCP 的 CallToolResult → ToolResult。

    结果一律转成文本（agentlab 的 ToolResult 只有字符串，见 base.py 的两条
    取舍）：text 块直接拼接，非文本块（image/audio/resource）标一句"没取
    回来"——模型知道有什么，也拿不到乱码。`isError: true` 是结果的一部分
    不是异常：工具说"这事没成"，模型需要看到它，转成 ToolResult(is_error=True)。
    """
    content_parts: list[str] = []
    for content_block in mcp_result.get("content", []):
        if not isinstance(content_block, Mapping):
            continue
        block_type = content_block.get("type", "text")
        if block_type == "text":
            text = content_block.get("text", "")
            content_parts.append(
                text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
            )
        else:
            content_parts.append(f"[{block_type} 内容：agentlab 只回文本，这一段没有取回来]")
    result_text = "\n".join(text_part for text_part in content_parts if text_part)
    is_error = bool(mcp_result.get("isError"))
    if not result_text:
        result_text = "（工具报错但没给说明）" if is_error else "（空结果）"
    return ToolResult(content=result_text, is_error=is_error)
