"""为单次任务创建客户端、工具注册表和 Agent，并在任务结束时释放连接。

终端负责审批与渲染，装配层只把回调交给 Shell 和 Agent。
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
from ..tools.builtin.view_skill import ViewSkill
from ..tools.command_policy import CommandPolicy
from ..tools.mcp.config import load_mcp_servers
from ..tools.mcp.manager import McpManager
from ..tools.registry import ToolRegistry
from ..tools.sandbox import SandboxMode
from .prompt import build_system_prompt
from .skill_discovery import discover_skills

log = logging.getLogger("agentlab.assembly.assemble")


@dataclass(frozen=True, slots=True)
class AgentOptions:
    """一次进程启动后不再变化的东西。放一起是为了传参时不用排七个位置参数。

    `base_prompt` 只含通用规则和项目指令。技能目录和记忆随任务刷新。
    """

    root: Path
    base_prompt: str
    max_steps: int
    model: str | None
    sandbox_mode: SandboxMode = "workspace-write"


async def run_agent(
    text: str,
    history: Sequence[Message],
    options: AgentOptions,
    on_event: EventHandler | None = None,
    approve: Approver | None = None,
) -> AgentResult:
    """跑一次任务：临时建客户端和注册表，跑完关掉。

    为什么每次重建而不是"进程启动时建一次"：`httpx.AsyncClient` 绑定 event loop，
    而这个入口用 `asyncio.run()` 跑任务——每次调用都是一个新循环。
    要么把整个 REPL 塞进一个循环里（输入就得走线程），要么每次重建（代价是重连一次 TCP）。
    选后者：一行 `asyncio.run` 换来 Ctrl-C 干净中断，值。
    """
    llm_client = _create_llm_client(options.model)
    # llm_client 之后的一切都在 try 里：装配路径任何一步抛错（输出存档、规则文件、
    # MCP 配置……），finally 都会关掉 httpx 连接池，不留泄漏。内层 finally 管
    # MCP 连接——manager 构造在内层 try 之前，load_mcp_servers 抛错时内层还没
    # 进入、不引用未赋值的 manager，由外层 aclose 兜底。
    try:
        # 大输出的副本写在工作区里：`read_file` 的沙箱本来就能读到它，模型照提示语里的路径
        # 就能把被压缩掉的全文读回来，不必重跑一遍命令。
        output_archive = OutputArchive(options.root)
        tool_registry = ToolRegistry(output_sink=output_archive)
        for tool in make_file_tools(options.root):
            tool_registry.register_tool(tool)
        tool_registry.register_tool(make_fetch_tool(output_archive))
        tool_registry.register_tool(SaveMemory())
        skills = discover_skills(options.root)
        if skills:
            tool_registry.register_tool(
                ViewSkill({skill.name: skill.markdown_path for skill in skills})
            )
        # 审批规则每 run 重新读一次：文件很小，换来"随手改了 rules 不用重启进程"。
        command_policy = CommandPolicy.load_policy()
        # approve 只透传，不看内容：`run_agent` 的职责是"跑任务"，不该知道终端长什么样。
        tool_registry.register_tool(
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
                    tool_registry.register_tool(tool)
                except ValueError as caught_error:
                    # 名字撞车或 schema 非法：这个工具不上架，别的照常。
                    log.warning("[mcp] 工具 %s 注册失败（%s），已跳过", tool.name, caught_error)
            agent = Agent(
                llm_client=llm_client,
                tool_registry=tool_registry,
                system_prompt=build_system_prompt(options.base_prompt, skills),
                max_steps=options.max_steps,
            )
            return await agent.run(text, history, on_event=on_event)
        finally:
            await mcp_manager.close_connections()
    finally:
        await llm_client.aclose()


def _create_llm_client(model: str | None) -> OpenAIClient:
    """`--model` 只是临时覆盖，不写回环境变量：环境是用户的环境。"""
    if model is None:
        return OpenAIClient.create_from_environment()
    api_key = os.environ.get("AGENTLAB_API_KEY", "")
    if not api_key:
        # 抛 AuthError 而不是 LLMError：让终端提示用户配置密钥，
        # 而不是一句干巴巴的 `LLMError：缺少 ...`。
        raise AuthError("缺少 AGENTLAB_API_KEY")
    return OpenAIClient(
        api_key=api_key,
        model=model,
        base_url=os.environ.get("AGENTLAB_BASE_URL", DEFAULT_BASE_URL),
    )
