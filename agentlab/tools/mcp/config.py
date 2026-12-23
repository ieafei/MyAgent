"""合并用户和工作区的 MCP 配置，项目级同名配置优先。

配置示例（`.agentlab/mcp.toml`）：

    [mcp_servers.filesystem]
    command = "npx"
    args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
    required = false

    [mcp_servers.jira]
    url = "https://jira.example.com/mcp"
    bearer_token_env_var = "JIRA_TOKEN"
    required = true
"""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("agentlab.tools.mcp")

MCP_CONFIG_DIR = ".agentlab"
MCP_CONFIG_FILE = "mcp.toml"

DEFAULT_STARTUP_TIMEOUT_SEC = 10.0
DEFAULT_TOOL_TIMEOUT_S = 120.0
"""MCP 工具默认最多占主循环 120 秒。

比 registry 的 30 秒默认长一个数量级：MCP 工具走网络 / 子进程，文件搜索类
工具跑一两分钟是常态。codex 的默认是 300 秒，取中间值，config 可覆写。
"""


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
    command_arguments: tuple[str, ...] = ()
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
        for config in _load_server_configs(path):
            configs_by_name[config.name] = config
    return tuple(configs_by_name.values())


def _load_server_configs(path: Path) -> tuple[McpServerConfig, ...]:
    """读一个 mcp.toml 的 `[mcp_servers]` 段，返回合法条目；文件读不了返回空元组。"""
    if not path.is_file():
        return ()
    try:
        config_document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as caught_error:
        log.warning("[mcp] 跳过 %s：读不了（%s）", path, caught_error)
        return ()
    server_entries = config_document.get("mcp_servers", {})
    if not isinstance(server_entries, dict):
        log.warning("[mcp] 跳过 %s：mcp_servers 必须是表（[mcp_servers.名字]）", path)
        return ()
    server_configs = [
        server_config
        for name, server_entry in server_entries.items()
        if (server_config := _parse_server_config(str(name), server_entry)) is not None
    ]
    return tuple(server_configs)


def _parse_server_config(name: str, server_entry: object) -> McpServerConfig | None:
    """一条 `[mcp_servers.名字]` → McpServerConfig；非法返回 None（调用方跳过）。"""
    if not isinstance(server_entry, dict):
        log.warning("[mcp] 跳过 server %r：不是表", name)
        return None
    command = _get_string_value(server_entry, "command")
    url = _get_string_value(server_entry, "url")
    if (command is None) == (url is None):
        # 同为 None 或同时都有：前者没东西可连，后者说不清走哪条路。
        log.warning("[mcp] 跳过 server %r：command（stdio）与 url（HTTP）必须二选一", name)
        return None
    command_arguments_value = server_entry.get("args")
    if command_arguments_value is None:
        command_arguments: list[str] = []  # 不配 args 是合法的（HTTP 或不带参数的 stdio）
    elif isinstance(command_arguments_value, list) and all(
        isinstance(argument, str) for argument in command_arguments_value
    ):
        command_arguments = command_arguments_value
    else:
        log.warning("[mcp] 跳过 server %r：args 必须是字符串数组", name)
        return None
    for key in ("env", "http_headers"):
        value = server_entry.get(key, {})
        if not (
            isinstance(value, dict)
            and all(isinstance(entry_value, str) for entry_value in value.values())
        ):
            log.warning("[mcp] 跳过 server %r：%s 必须是「字符串 → 字符串」表", name, key)
            return None
    return McpServerConfig(
        name=name,
        command=command,
        command_arguments=tuple(command_arguments),
        env=dict(server_entry.get("env", {})),
        cwd=_get_string_value(server_entry, "cwd"),
        url=url,
        http_headers=dict(server_entry.get("http_headers", {})),
        bearer_token_env_var=_get_string_value(server_entry, "bearer_token_env_var"),
        startup_timeout_sec=_get_numeric_value(
            server_entry, "startup_timeout_sec", DEFAULT_STARTUP_TIMEOUT_SEC
        ),
        tool_timeout_s=_get_numeric_value(server_entry, "tool_timeout_s", DEFAULT_TOOL_TIMEOUT_S),
        required=bool(server_entry.get("required", False)),
    )


def _get_string_value(table: Mapping[str, Any], key: str) -> str | None:
    value = table.get(key)
    return value if isinstance(value, str) else None


def _get_numeric_value(table: Mapping[str, Any], key: str, default: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        log.warning("[mcp] %s 不是数字，用默认 %.0f 秒", key, default)
        return default
    return float(value)
