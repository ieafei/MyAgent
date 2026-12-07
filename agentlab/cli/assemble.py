"""装配：一次 run 需要的东西——客户端、工具注册表、`Agent`。

`cli.py` 原来只做三件事（装配 / 对话 / 展示），拆成子包后这一半负责"装配"：
读环境、建客户端、注册工具、建 `Agent`。它**不该知道终端长什么样**——`approve`
只透传、不看内容；`on_event` 只转发、不解释。渲染是 `render.py` 的事。
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..core.events import EventHandler
from ..llm.base import AuthError
from ..llm.openai_compat import DEFAULT_BASE_URL, OpenAIClient
from ..core.loop import Agent
from ..storage import OutputArchive
from ..tools.builtin.fetch import make_fetch_tool
from ..tools.builtin.fs import make_file_tools
from ..tools.builtin.shell import Approver, make_shell_tool
from ..tools.command_policy import CommandPolicy
from ..tools.sandbox import SandboxMode
from ..tools.registry import ToolRegistry
from ..core.types import AgentResult, Message

SYSTEM_PROMPT = """你是运行在用户本机终端里的 agent，工作区根目录是 {root}。

工具分三类：
- 文件：list_files / read_file / grep / write_file / edit_file。路径必须在工作区内。
- 网络：fetch。GET 一个 http/https 地址，返回状态码与正文。只读、无副作用，不需要确认。
- shell：在工作区根目录执行一条命令（测试、构建、git、格式转换）。**每次执行前，
  用户都会看到完整命令并要求确认**，所以命令要写完整、能独立读懂。

先看清楚再动手：不确定路径就先 list_files / grep 确认，不要凭猜改文件。
读、写、改文件优先用专用工具——它们有路径约束，报错也更清楚。
改完用一两句话说明改了什么；失败就如实说失败，不要编造结果。
命令被拒绝时不要原样重试，换一种做法或直接问用户。

只做用户要求的事：**不要顺手新建记忆、笔记、TODO 这类文件**，也不要改与任务无关的文件。
真要落盘，先问一句。"""


def _load_project_instructions(root: Path) -> str:
    """读项目级指令：`<root>/AGENTS.md`，再叠加 `<root>/AGENTS.override.md`（个人覆盖）。

    两个都没有就返回空串，调用方不用判 None。override 放后面：同名约定由后者覆盖，
    它是「只对我这台机器生效、不进 git」的个人规则，所以不进版本库。
    """
    parts: list[str] = []
    for filename in ("AGENTS.md", "AGENTS.override.md"):
        path = root / filename
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                parts.append(content)
    return "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class _Options:
    """一次进程启动后不再变化的东西。放一起是为了传参时不用排七个位置参数。"""

    root: Path
    system: str
    max_steps: int
    model: str | None
    sandbox_mode: SandboxMode = "workspace-write"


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
    # 大输出的副本写在工作区里：`read_file` 的沙箱本来就能读到它，模型照提示语里的路径
    # 就能把被压缩掉的全文读回来，不必重跑一遍命令。
    output_archive = OutputArchive(options.root)
    tool_registry = ToolRegistry(output_sink=output_archive)
    for tool in make_file_tools(options.root):
        tool_registry.register(tool)
    tool_registry.register(make_fetch_tool(output_archive))
    # 审批规则每 run 重新读一次：文件很小，换来"随手改了 rules 不用重启进程"。
    command_policy = CommandPolicy.load()
    # approve 只透传，不看内容：`_ask` 的职责是"跑任务"，不该知道终端长什么样。
    tool_registry.register(
        make_shell_tool(options.root, approve, output_archive, command_policy, options.sandbox_mode)
    )
    agent = Agent(
        client=client,
        registry=tool_registry,
        system_prompt=options.system,
        max_steps=options.max_steps,
    )
    try:
        return await agent.run(text, history, on_event=on_event)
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
