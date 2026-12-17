"""装配：一次 run 需要的东西——客户端、工具注册表、`Agent`。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），2026-12-11 装配部分独立成
`assembly/` 包后，这一半负责"装配"：读环境、建客户端、注册工具、建 `Agent`。
它**不该知道终端长什么样**——`approve` 只透传、不看内容；`on_event` 只转发、
不解释。渲染是 `cli/render.py` 的事。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..core.agent import Agent
from ..core.events import EventHandler
from ..core.types import AgentResult, Message
from ..llm.base import AuthError
from ..llm.openai_compat import DEFAULT_BASE_URL, OpenAIClient
from ..storage import OutputArchive
from ..tools.builtin.fetch import make_fetch_tool
from ..tools.builtin.fs import make_file_tools
from ..tools.builtin.memory import SaveMemory
from ..tools.builtin.shell import Approver, make_shell_tool
from ..tools.command_policy import CommandPolicy
from ..tools.mcp_manager import McpManager, load_mcp_servers
from ..tools.registry import ToolRegistry
from ..tools.sandbox import SandboxMode
from .memory import format_memory_section, load_memory

log = logging.getLogger("agentlab.assembly.assemble")

SYSTEM_PROMPT = """你是运行在用户本机终端里的 agent，工作区根目录是 __ROOT__。

工具分两组：
- 内置：文件（list_files / read_file / grep / write_file / edit_file，路径必须在工作区内）、
  fetch（GET 一个 http/https 地址，返回状态码与正文，只读、无副作用，不需要确认）、
  shell（在工作区根目录执行一条命令——测试、构建、git、格式转换。**按审批规则，
  命令可能直接执行，也可能先展示给用户确认**，所以命令要写完整、能独立读懂）。
- MCP（名字带 `mcp__` 前缀）：来自工作区 `.agentlab/mcp.toml` 里配置的外部服务，
  能力看各自的工具描述。

先看清楚再动手：不确定路径就先 list_files / grep 确认，不要凭猜改文件。
读、写、改文件优先用专用工具——它们有路径约束，报错也更清楚。
改完用一两句话说明改了什么；失败就如实说失败，不要编造结果。
命令被拒绝时不要原样重试，换一种做法或直接问用户。

只做用户要求的事：**不要顺手新建记忆、笔记、TODO 这类文件**，也不要改与任务无关的文件。
真要落盘，先问一句。跨会话记忆（用户偏好、经验教训）走 `save_memory` 工具，不落工作区文件。"""


def render_system_prompt(root: Path) -> str:
    """把模板里的工作区根目录占位符换成真实路径。

    用 `str.replace` 而不是 `str.format`：工作区路径可能含花括号
    （如 `/tmp/{wip}/ws`），format 会把路径里的花括号也当占位符解析，
    撞上就 KeyError。
    """
    return SYSTEM_PROMPT.replace("__ROOT__", str(root))


def _load_project_instructions(root: Path) -> str:
    """读项目级指令，两级合并：

    1. `~/.agentlab/AGENTS.md`——用户级全局（跨项目生效的个人规矩）；
    2. `<root>/AGENTS.md`——项目级；
    3. `<root>/AGENTS.override.md`——项目内的个人覆盖（不进 git）。

    顺序即优先级：后读的排在后面，system prompt 里后文压前文——项目比全局更具体。
    三个都没有就返回空串，调用方不用判 None。
    """
    parts: list[str] = []
    for path in (
        Path.home() / ".agentlab" / "AGENTS.md",
        root / "AGENTS.md",
        root / "AGENTS.override.md",
    ):
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                parts.append(content)
    return "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class _Options:
    """一次进程启动后不再变化的东西。放一起是为了传参时不用排七个位置参数。

    `system` 只含进程期固定的三段（通用规则 + AGENTS.md + skills）——
    第四段（跨会话记忆）每轮 run 由 `_build_system_prompt` 重读重拼。
    """

    root: Path
    system: str
    max_steps: int
    model: str | None
    sandbox_mode: SandboxMode = "workspace-write"


def _build_system_prompt(options: _Options) -> str:
    """拼完整 system prompt：进程期固定的三段 + 每轮重读的记忆段。

    AGENTS.md / skills 是启动期资源，进程内不变；记忆不同——save_memory
    工具写盘后，同一 REPL 的下一轮就该看到新内容，所以每轮 run 都重读重拼。
    什么每轮更新、什么进程期固定，这条边界是 memory 设计的地基。
    """
    memory_section = format_memory_section(load_memory())
    return f"{options.system}\n\n{memory_section}" if options.system else memory_section


async def _ask(
    text: str,
    history: Sequence[Message],
    options: _Options,
    on_event: EventHandler | None = None,
    approve: Approver | None = None,
) -> AgentResult:
    """跑一次任务：临时建客户端和注册表，跑完关掉。

    为什么每次重建而不是"进程启动时建一次"：`httpx.AsyncClient` 绑定 event loop，
    而这个入口用 `asyncio.run()` 跑任务——每次调用都是一个新循环。
    要么把整个 REPL 塞进一个循环里（输入就得走线程），要么每次重建（代价是重连一次 TCP）。
    选后者：一行 `asyncio.run` 换来 Ctrl-C 干净中断，值。
    """
    client = _client(options.model)
    # client 之后的一切都在 try 里：装配路径任何一步抛错（输出存档、规则文件、
    # MCP 配置……），finally 都会关掉 httpx 连接池，不留泄漏。内层 finally 管
    # MCP 连接——manager 构造在内层 try 之前，load_mcp_servers 抛错时内层还没
    # 进入、不引用未赋值的 manager，由外层 aclose 兜底。
    try:
        # 大输出的副本写在工作区里：`read_file` 的沙箱本来就能读到它，模型照提示语里的路径
        # 就能把被压缩掉的全文读回来，不必重跑一遍命令。
        output_archive = OutputArchive(options.root)
        tool_registry = ToolRegistry(output_sink=output_archive)
        for tool in make_file_tools(options.root):
            tool_registry.register(tool)
        tool_registry.register(make_fetch_tool(output_archive))
        tool_registry.register(SaveMemory())
        # 审批规则每 run 重新读一次：文件很小，换来"随手改了 rules 不用重启进程"。
        command_policy = CommandPolicy.load()
        # approve 只透传，不看内容：`_ask` 的职责是"跑任务"，不该知道终端长什么样。
        tool_registry.register(
            make_shell_tool(
                options.root, approve, output_archive, command_policy, options.sandbox_mode
            )
        )
        # MCP 连接绑定事件循环（和 httpx 客户端同一约束），所以每 run 重新连接全部 server；
        # required server 起不来时 load_tools 抛 McpStartupError，本次 run 在开工前就中止。
        # manager 只负责"连 + 转"（适配成 McpTool），注册进 registry 是装配层的事。
        mcp_manager = McpManager(load_mcp_servers(options.root))
        try:
            for tool in await mcp_manager.load_tools():
                try:
                    tool_registry.register(tool)
                except ValueError as exc:
                    # 名字撞车或 schema 非法：这个工具不上架，别的照常。
                    log.warning("[mcp] 工具 %s 注册失败（%s），已跳过", tool.name, exc)
            agent = Agent(
                client=client,
                registry=tool_registry,
                system_prompt=_build_system_prompt(options),
                max_steps=options.max_steps,
            )
            return await agent.run(text, history, on_event=on_event)
        finally:
            await mcp_manager.close()
    finally:
        await client.aclose()


def _client(model: str | None) -> OpenAIClient:
    """`--model` 只是临时覆盖，不写回环境变量：环境是用户的环境。"""
    if model is None:
        return OpenAIClient.from_env()
    api_key = os.environ.get("AGENTLAB_API_KEY", "")
    if not api_key:
        # 抛 AuthError 而不是 LLMError：走 `_run` 的鉴权分支，用户能拿到"去配 key"的提示，
        # 而不是一句干巴巴的 `LLMError：缺少 ...`。
        raise AuthError("缺少 AGENTLAB_API_KEY")
    return OpenAIClient(
        api_key=api_key,
        model=model,
        base_url=os.environ.get("AGENTLAB_BASE_URL", DEFAULT_BASE_URL),
    )
