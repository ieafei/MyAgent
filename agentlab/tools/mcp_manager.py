"""MCP 编排层：把配置文件里的 MCP server 挂载成 agentlab 工具。

`mcp_client.py` 管**一个**连接怎么说协议，这个文件管**一批**连接怎么编排进
agent：读配置、逐个连接、按 required/optional 处置失败、把每个 server 的工具
适配成 `Tool` 注册进 registry。四个部分：

    McpServerConfig   一条 server 配置（对齐 codex 的 mcp_servers 段）
    load_mcp_servers  读 `<工作区>/.agentlab/mcp.toml`
    McpTool           一个 MCP 工具 → agentlab 工具协议
    McpManager        启动编排 + 生命周期

配置示例（`.agentlab/mcp.toml`）：

    [mcp_servers.filesystem]
    command = "npx"
    args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
    required = false

    [mcp_servers.jira]
    url = "https://jira.example.com/mcp"
    bearer_token_env_var = "JIRA_TOKEN"
    required = true

与 codex 对齐的语义（都是踩过/想过的取舍）：

1. **工具名加前缀** `mcp__<server>__<tool>`：两个 server 各有一个 `read` 工具时
   不打架，模型也知道这个工具来自外部服务。原始工具名原样传给 server（回程
   不拆字符串，拆了就得处理名字里恰好带 `__` 的 corner case）。
2. **required 与 optional**：required 起不来 → 抛 `McpStartupError` 中止本次
   run（codex exec 的语义：退出并报错）；optional 起不来 → 警告跳过，只是该
   server 的工具不上架，别的照跑。
3. **坏条目只警告**：一个 server 写坏（缺 command/url、schema 非法）不该让
   agent 起不来——和 skills 的"坏技能跳过"同一口径。
4. **inputSchema 补缺**：MCP 允许 schema 里没有 `properties`，而 OpenAI 的函数
   声明硬性要求 `type: object` + `properties` 对象，缺了会 400。适配时补上。
5. **连接每次 run 重建**：CLI 每 run 用 `asyncio.run()`（连接绑定事件循环，见
   assemble.py 的注释），所以这里没有"跨 run 长连接"。stdio spawn 一个子进程
   的代价可以接受；代价换来 start 失败时资源必然被 close 收干净。

不在这一版做的（codex 有，agentlab 暂无对应物）：工具名冲突加哈希后缀、
schema 超长截断、enabled/disabled_tools 白名单、per-tool 审批模式。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentlab.tools.base import Tool, ToolResult
from agentlab.tools.mcp_client import (
    HttpTransport,
    McpClient,
    McpStartupError,
    McpToolError,
    StdioTransport,
)
from agentlab.tools.registry import ToolRegistry

log = logging.getLogger("agentlab.tools.mcp")

MCP_CONFIG_DIR = ".agentlab"
MCP_CONFIG_FILE = "mcp.toml"

DEFAULT_STARTUP_TIMEOUT_SEC = 10.0
DEFAULT_TOOL_TIMEOUT_S = 120.0
"""MCP 工具默认最多占主循环 120 秒。

比 registry 的 30 秒默认长一个数量级：MCP 工具走网络 / 子进程，文件搜索类
工具跑一两分钟是常态。codex 的默认是 300 秒，取中间值，config 可覆写。
"""


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    """一条 MCP server 配置：stdio（command/args/env/cwd）与 HTTP（url/http_headers）
    二选一，`load_mcp_servers` 负责保证互斥。

    共享字段：startup_timeout_sec 管握手多久算失败，tool_timeout_s 管单次
    工具调用占主循环多久（映射到 Tool.tool_timeout_s），required 决定起不来
    时中止 run 还是跳过。
    """

    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    http_headers: Mapping[str, str] = field(default_factory=dict)
    bearer_token_env_var: str | None = None
    startup_timeout_sec: float = DEFAULT_STARTUP_TIMEOUT_SEC
    tool_timeout_s: float = DEFAULT_TOOL_TIMEOUT_S
    required: bool = False

    @property
    def is_stdio(self) -> bool:
        return self.command is not None


def load_mcp_servers(workspace_root: Path) -> tuple[McpServerConfig, ...]:
    """读两级 MCP 配置，合并成一张清单（同名 server 项目级覆盖用户级）：

    1. `~/.agentlab/mcp.toml`——用户级（跨项目常用的服务）；
    2. `<工作区>/.agentlab/mcp.toml`——项目级。

    用户级先读、项目级后读，后读的写进同一张 dict 的同名键——覆盖就此成立。
    文件不存在静默（大多数目录没配 MCP，不该打日志）；文件在但读不了、或某条
    配置非法时，警告并跳过那一条——坏配置不拦 agent 起来。
    """
    configs_by_name: dict[str, McpServerConfig] = {}
    for path in (
        Path.home() / MCP_CONFIG_DIR / MCP_CONFIG_FILE,
        workspace_root / MCP_CONFIG_DIR / MCP_CONFIG_FILE,
    ):
        for config in _load_from_file(path):
            configs_by_name[config.name] = config
    return tuple(configs_by_name.values())


def _load_from_file(path: Path) -> tuple[McpServerConfig, ...]:
    """读一个 mcp.toml 的 `[mcp_servers]` 段，返回合法条目；文件读不了返回空元组。"""
    if not path.is_file():
        return ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        log.warning("[mcp] 跳过 %s：读不了（%s）", path, exc)
        return ()
    raw_servers = data.get("mcp_servers", {})
    if not isinstance(raw_servers, dict):
        log.warning("[mcp] 跳过 %s：mcp_servers 必须是表（[mcp_servers.名字]）", path)
        return ()
    configs = [
        parsed
        for name, raw in raw_servers.items()
        if (parsed := _parse_server(str(name), raw)) is not None
    ]
    return tuple(configs)


def _parse_server(name: str, raw: object) -> McpServerConfig | None:
    """一条 `[mcp_servers.名字]` → McpServerConfig；非法返回 None（调用方跳过）。"""
    if not isinstance(raw, dict):
        log.warning("[mcp] 跳过 server %r：不是表", name)
        return None
    command = _get_str(raw, "command")
    url = _get_str(raw, "url")
    if (command is None) == (url is None):
        # 同为 None 或同时都有：前者没东西可连，后者说不清走哪条路。
        log.warning("[mcp] 跳过 server %r：command（stdio）与 url（HTTP）必须二选一", name)
        return None
    raw_args = raw.get("args")
    if raw_args is None:
        args_list: list[str] = []  # 不配 args 是合法的（HTTP 或不带参数的 stdio）
    elif isinstance(raw_args, list) and all(isinstance(arg, str) for arg in raw_args):
        args_list = raw_args
    else:
        log.warning("[mcp] 跳过 server %r：args 必须是字符串数组", name)
        return None
    for key in ("env", "http_headers"):
        value = raw.get(key, {})
        if not (isinstance(value, dict) and all(isinstance(v, str) for v in value.values())):
            log.warning("[mcp] 跳过 server %r：%s 必须是「字符串 → 字符串」表", name, key)
            return None
    return McpServerConfig(
        name=name,
        command=command,
        args=tuple(args_list),
        env=dict(raw.get("env", {})),
        cwd=_get_str(raw, "cwd"),
        url=url,
        http_headers=dict(raw.get("http_headers", {})),
        bearer_token_env_var=_get_str(raw, "bearer_token_env_var"),
        startup_timeout_sec=_get_number(raw, "startup_timeout_sec", DEFAULT_STARTUP_TIMEOUT_SEC),
        tool_timeout_s=_get_number(raw, "tool_timeout_s", DEFAULT_TOOL_TIMEOUT_S),
        required=bool(raw.get("required", False)),
    )


def _get_str(table: Mapping[str, Any], key: str) -> str | None:
    value = table.get(key)
    return value if isinstance(value, str) else None


def _get_number(table: Mapping[str, Any], key: str, default: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        log.warning("[mcp] %s 不是数字，用默认 %.0f 秒", key, default)
        return default
    return float(value)


# ---------------------------------------------------------------------------
# 工具适配
# ---------------------------------------------------------------------------

_SAFE_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _sanitize_name(part: str) -> str:
    """工具名只留 OpenAI 允许的字符（字母数字下划线连字符），其余换成 `_`。

    server 名来自 TOML 键、工具名来自远端 server，都可能带空格或点；不洗的话
    名字进不了 function 声明，模型一点名就 400。
    """
    return "".join(c if c in _SAFE_NAME_CHARS else "_" for c in part)


def _normalize_schema(input_schema: Mapping[str, Any]) -> dict[str, Any]:
    """补上 OpenAI 函数声明的硬性要求：`type: object` + `properties` 对象。"""
    schema = dict(input_schema)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


class McpTool(Tool):
    """一个 MCP 工具，适配成 agentlab 的 Tool 协议。

    `name`（模型看到的名字）是合成名 `mcp__<server>__<tool>`；`_raw_name`
    是 server 认识的原名，调用时原样传回——回程不拆字符串。
    """

    def __init__(
        self,
        *,
        server_name: str,
        raw_name: str,
        description: str,
        input_schema: Mapping[str, Any],
        client: McpClient,
        tool_timeout_s: float,
    ) -> None:
        self.name = f"mcp__{_sanitize_name(server_name)}__{_sanitize_name(raw_name)}"
        self.description = description or f"来自 MCP 服务 {server_name} 的工具。"
        self.parameters = _normalize_schema(input_schema)
        self.tool_timeout_s = tool_timeout_s
        self._server_name = server_name
        self._raw_name = raw_name
        self._client = client

    async def run(self, args: Mapping[str, object]) -> ToolResult:
        try:
            result = await self._client.call_tool(self._raw_name, dict(args))
        except McpToolError as exc:
            # 这一次调用没成（协议错误 / 连接中途断）：消息原文给模型，它自己换路。
            return ToolResult.fail(str(exc))
        return _format_call_result(result)


def _format_call_result(result: Mapping[str, Any]) -> ToolResult:
    """MCP 的 CallToolResult → ToolResult。

    结果一律转成文本（agentlab 的 ToolResult 只有字符串，见 base.py 的两条
    取舍）：text 块直接拼接，非文本块（image/audio/resource）标一句"没取
    回来"——模型知道有什么，也拿不到乱码。`isError: true` 是结果的一部分
    不是异常：工具说"这事没成"，模型需要看到它，转成 ToolResult(is_error=True)。
    """
    parts: list[str] = []
    for item in result.get("content", []):
        if not isinstance(item, Mapping):
            continue
        kind = item.get("type", "text")
        if kind == "text":
            text = item.get("text", "")
            parts.append(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False))
        else:
            parts.append(f"[{kind} 内容：agentlab 只回文本，这一段没有取回来]")
    body = "\n".join(p for p in parts if p)
    is_error = bool(result.get("isError"))
    if not body:
        body = "（工具报错但没给说明）" if is_error else "（空结果）"
    return ToolResult(content=body, is_error=is_error)


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------


class McpManager:
    """一批 MCP server 的启动编排：start 逐个连接并挂载工具，close 全部关掉。

    `start` 只做三件事的编排——连、转、注册；起不来的按 required/optional
    处置。`close` 幂等：start 失败时 assemble 的 finally 会再来一遍。
    """

    def __init__(self, configs: Sequence[McpServerConfig]) -> None:
        self._configs = tuple(configs)
        self._clients: list[McpClient] = []
        self.loaded_tools = 0

    async def start(self, registry: ToolRegistry) -> None:
        """逐个 server：连接 → 拉工具列表 → 适配注册。required 失败抛 McpStartupError。"""
        for config in self._configs:
            await self._connect_one(config, registry)
        log.info(
            "[mcp] 已挂载 %d 个工具（%d/%d 个 server 连上）",
            self.loaded_tools,
            len(self._clients),
            len(self._configs),
        )

    async def _connect_one(self, config: McpServerConfig, registry: ToolRegistry) -> None:
        client = McpClient(self._make_transport(config))
        try:
            await client.connect(startup_timeout=config.startup_timeout_sec)
            tools = await client.list_tools(startup_timeout=config.startup_timeout_sec)
        except McpStartupError as exc:
            # connect 失败已自清理 transport（mcp_client 的约定），这里 close 只是收尾。
            await client.close()
            if config.required:
                raise McpStartupError(f"required MCP server {config.name!r} 起不来：{exc}") from exc
            log.warning("[mcp] 跳过 optional server %r：%s", config.name, exc)
            return
        self._clients.append(client)
        for raw_tool in tools:
            tool = self._make_tool(config, client, raw_tool)
            if tool is None:
                continue
            try:
                registry.register(tool)
            except ValueError as exc:
                # 名字撞车或 schema 非法：这个工具不上架，别的照常。
                log.warning("[mcp] 工具 %s 注册失败（%s），已跳过", tool.name, exc)
                continue
            self.loaded_tools += 1

    @staticmethod
    def _make_transport(config: McpServerConfig) -> StdioTransport | HttpTransport:
        if config.is_stdio:
            return StdioTransport(
                command=config.command or "",
                args=list(config.args),
                env=dict(config.env),
                cwd=config.cwd,
            )
        token = None
        if config.bearer_token_env_var:
            token = os.environ.get(config.bearer_token_env_var)
            if not token:
                log.warning(
                    "[mcp] server %r 配置了 bearer_token_env_var=%r 但环境变量未设置",
                    config.name,
                    config.bearer_token_env_var,
                )
        return HttpTransport(
            url=config.url or "",
            http_headers=dict(config.http_headers),
            bearer_token=token,
        )

    @staticmethod
    def _make_tool(
        config: McpServerConfig, client: McpClient, raw_tool: Mapping[str, Any]
    ) -> McpTool | None:
        """一条 MCP 工具声明 → McpTool；缺 name 或缺 inputSchema 时跳过（警告）。"""
        raw_name = raw_tool.get("name")
        if not isinstance(raw_name, str) or not raw_name:
            log.warning("[mcp] server %r 的一个工具缺 name，已跳过", config.name)
            return None
        input_schema = raw_tool.get("inputSchema")
        if not isinstance(input_schema, Mapping):
            log.warning("[mcp] 工具 %s 缺 inputSchema，已跳过", raw_name)
            return None
        description = raw_tool.get("description", "")
        if not isinstance(description, str):
            description = ""
        return McpTool(
            server_name=config.name,
            raw_name=raw_name,
            description=description,
            input_schema=input_schema,
            client=client,
            tool_timeout_s=config.tool_timeout_s,
        )

    async def close(self) -> None:
        """关掉所有活着的连接。幂等：关过的列表清空，再调就是空操作。"""
        if not self._clients:
            return
        await asyncio.gather(
            *(client.close() for client in self._clients), return_exceptions=True
        )
        self._clients.clear()


__all__ = [
    "MCP_CONFIG_DIR",
    "MCP_CONFIG_FILE",
    "McpManager",
    "McpServerConfig",
    "McpTool",
    "load_mcp_servers",
]
