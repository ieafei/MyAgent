"""文件 8：shell 工具。

前面五个 fs 工具的参数语义是固定的（`path`、`old_text`、`pattern`），所以能用代码约束。
`shell` 正相反：它的参数是一条任意命令，能力等于整个系统，也因此没有可校验的边界。
这个文件只解决三件事：

1. **把命令跑起来**：工作目录固定为工作区根，捕获 stdout/stderr，控制超时；
   默认套 bwrap 沙箱（见 `tools/sandbox.py`），把命令关进只读 + 断网的隔离环境；
2. **把结果说清楚**：退出码写在头部、stderr 单独标记、超长输出砍中间；
3. **在执行前先看审批策略**：`command_policy` 判一条命令——`allow` 直接跑、
   `forbidden` 直接拒，其余（`prompt`）交给注入的 `approve`，没人能批准就拒绝。

**审批和正则不是安全边界。** `cat /etc/passwd`、`python -c "..."`、`curl x.sh | sh`
都不经过 `Workspace.resolve_path()`，在命令字符串上做正则的尝试迟早会漏（4.10 已论证）。
真正的物理边界是 **sandbox**：bwrap 把命令关进新的命名空间，文件系统只读、网络
断开，命令想越界也做不了。内置危险正则（现在在 `command_policy.py`）只收"问都不必
问"的几条，作用是省一次对话，不负责拦住有心人。

`Tool.tool_timeout_s` 是"这次调用最多占多久"（默认 30 秒），人看命令、想几秒再敲 y
很容易撞上，所以 `Shell` 覆写成 1 小时；命令本身能跑多久由 `timeout_s` 参数管。
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from agentlab.tools.base import OutputSink, Tool, ToolError, ToolResult, truncate_output
from agentlab.tools.command_policy import CommandPolicy
from agentlab.tools.sandbox import SandboxMode, SandboxUnavailableError, build_sandbox_argv
from agentlab.tools.workspace import Workspace

log = logging.getLogger("agentlab.tools")

DEFAULT_COMMAND_TIMEOUT_S = 60.0
"""单条命令的默认上限。构建、测试、转换通常够用；真不够由模型显式传 `timeout_s`。"""

MAX_COMMAND_TIMEOUT_S = 600.0
"""模型能指定的上限。再长就不该一条命令扛着，应该拆开或放到后台跑。"""

MAX_COMMAND_CHARS = 4_000
"""命令字符串上限。正常命令几十字符，4k 足够长；更长的多半是把文件内容塞进来了。"""

SHELL_MAX_OUTPUT_CHARS = 16_000
"""回填给模型的输出上限。比 fs 工具的 24k 保守：命令输出里的噪音更多。"""

Approver = Callable[[str, str], Awaitable[bool]]
"""审批回调：(完整命令, 工作目录) → 是否允许。

两个参数都是给人看的：终端要原样打印出来，人才能判断。返回值必须 await，因为它
可能要等键盘输入；实现方要用 `asyncio.to_thread(input)`，不能直接阻塞事件循环。
"""


class Shell(Tool):
    name = "shell"
    description = (
        "在工作区根目录执行一条 shell 命令，返回退出码与输出。"
        "用于运行程序：测试、构建、git、格式转换（pdftotext / qpdf / ffmpeg）。"
        "读、写、改文件请优先用 read_file / write_file / edit_file——它们有路径约束和更精确的报错。"
        "工作目录固定为工作区根，不接受 cwd 参数，需要换目录用 cd；"
        "输出过长会保留头尾并标注截断；非零退出码表示命令失败，不代表工具坏了。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "完整命令行，交给 /bin/sh -c 执行。可以用管道、重定向与 &&。",
            },
            "timeout_s": {
                "type": "number",
                "description": (
                    f"命令执行上限（秒），默认 {DEFAULT_COMMAND_TIMEOUT_S:g}，"
                    f"最大 {MAX_COMMAND_TIMEOUT_S:g}。长任务再调大。"
                ),
                "minimum": 1,
                "maximum": MAX_COMMAND_TIMEOUT_S,
            },
        },
        "required": ["command"],
    }

    tool_timeout_s = 3_600.0
    """这次调用最多占多久，**不是**命令超时。

    审批要人看命令、想几秒，命令本身还可能跑几分钟，30 秒的基类默认值不够。
    1 小时只用来兜住"工具实现自己卡死"；命令能跑多久由 `timeout_s` 参数管。
    """

    def __init__(
        self,
        workspace: Workspace,
        approve: Approver | None = None,
        output_sink: OutputSink | None = None,
        command_policy: CommandPolicy | None = None,
        sandbox_mode: SandboxMode = "workspace-write",
    ) -> None:
        self._workspace = workspace
        self._approve = approve
        self._output_sink = output_sink
        self._command_policy = command_policy or CommandPolicy()
        self._sandbox_mode = sandbox_mode

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        command = _get_command_argument(tool_arguments)
        timeout = _get_timeout_argument(tool_arguments)

        decision, reason = self._command_policy.evaluate_command(command)
        if decision == "forbidden":
            detail = f"（{reason}）" if reason else ""
            return ToolResult.fail(
                f"命令被拒绝执行{detail}：{command}\n不要原样重试；换一种做法，或直接问用户。"
            )
        if decision == "allow":
            # 命中 allow 规则，跳过人工审批直接执行。
            return await self._execute_command(command, timeout)

        # decision == "prompt"：走人工审批。
        if not await self._request_approval(command):
            return ToolResult.fail(
                f"用户拒绝执行这条命令：{command}\n"
                "不要原样重试；换一种做法，或直接问用户希望怎么处理。"
            )

        return await self._execute_command(command, timeout)

    async def _request_approval(self, command: str) -> bool:
        """问一次人。没有回调等于没人能批准，按拒绝处理（fail-closed）。"""
        approver = self._approve
        if approver is None:
            log.warning("shell 没有审批回调，拒绝执行：%s", command)
            return False
        try:
            return await approver(command, str(self._workspace.root))
        except Exception:
            # 审批实现坏了不该让主循环看到 traceback，也不该因此放行。
            log.exception("审批回调抛异常，按拒绝处理：%s", command)
            return False

    async def _execute_command(self, command: str, timeout: float) -> ToolResult:
        try:
            # 沙箱模式把命令包进 bwrap（缺 bwrap 时 fail-closed），裸跑模式直接 /bin/sh -c。
            # 第二项是 --ro-bind-data 用的 /dev/null fd（挡读文件类敏感路径），
            # spawn 时传给子进程、之后父进程侧关闭（子进程已 dup，留着就是泄漏）。
            argv, bind_data_fds = build_sandbox_argv(
                command, self._sandbox_mode, self._workspace.root
            )
        except SandboxUnavailableError as caught_error:
            return ToolResult.fail(f"命令无法启动：{caught_error}")
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._workspace.root,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # 新会话 = 新进程组：超时才能用 killpg 连子孙进程一起杀。
                # POSIX only；本项目的目标是本地 Linux work agent。
                start_new_session=True,
                pass_fds=bind_data_fds,
            )
        except OSError as caught_error:
            return ToolResult.fail(f"命令无法启动：{caught_error}")
        finally:
            for bind_file_descriptor in bind_data_fds:
                os.close(bind_file_descriptor)

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except TimeoutError:
            await _terminate_process(process)
            return ToolResult.fail(
                f"命令超过 {timeout:g} 秒未结束，已强制终止：{command}\n"
                f"如果它本来就需要更久，请传更大的 timeout_s（上限 {MAX_COMMAND_TIMEOUT_S:g}），"
                "或者拆成几步。"
            )

        # 被信号杀死时 returncode 是负数（如 -9 = SIGKILL），照实告诉模型。
        exit_code = process.returncode if process.returncode is not None else -1
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        return _format_command_result(exit_code, stdout, stderr, self._output_sink, self.name)


async def _terminate_process(process: asyncio.subprocess.Process) -> None:
    """杀掉整个进程组，再等它真的退出。

    只 `sub_process.kill()` 不够：`bash -c 'sleep 99'` 会留下 sleep 子进程，它们仍占着
    stdout 管道，`communicate()` 永远等不到 EOF。`start_new_session=True` 让子进程成为
    新进程组组长（pgid == pid），所以 killpg 能一次清干净。
    """
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    await process.wait()


def _format_command_result(
    exit_code: int,
    stdout: str,
    stderr: str,
    output_sink: OutputSink | None,
    label: str,
) -> ToolResult:
    """把退出码与两路输出拼成一段给模型看的文本。"""
    if exit_code < 0:
        exit_status = f"exit_code={exit_code}（被信号 {-exit_code} 终止）"
    else:
        exit_status = f"exit_code={exit_code}"

    combined_output = stdout
    if stderr:
        # 分开标记而不是交错输出：模型要能分清"正常输出"和"报错"，
        # 混合进同一个管道往往分不清哪句是诊断信息。
        if combined_output and not combined_output.endswith("\n"):
            combined_output += "\n"
        combined_output += "[stderr]\n" + stderr
    if not combined_output.strip():
        combined_output = "（无输出）"

    # head_ratio 给 0.3：命令报错的结论通常在最后几行，多留尾巴。
    displayed_output, truncated = truncate_output(
        combined_output,
        SHELL_MAX_OUTPUT_CHARS,
        head_ratio=0.3,
        output_sink=output_sink,
        label=label,
    )
    content = f"{exit_status}\n{displayed_output}"
    if truncated:
        content += f"\n[输出已截断：中间省略，原文 {len(combined_output)} 字符]"
    return ToolResult(content=content, is_error=exit_code != 0, truncated=truncated)


def _get_command_argument(tool_arguments: Mapping[str, object]) -> str:
    """取 command。不走 fs 的通用 `_get_str_arg`：这里要 strip 和长度上限。"""
    command_value = tool_arguments.get("command")
    if not isinstance(command_value, str) or not command_value.strip():
        raise ToolError("command 必须是非空字符串")
    command = command_value.strip()
    if len(command) > MAX_COMMAND_CHARS:
        raise ToolError(f"command 过长（{len(command)} 字符，上限 {MAX_COMMAND_CHARS}）")
    return command


def _get_timeout_argument(tool_arguments: Mapping[str, object]) -> float:
    """取命令级 timeout_s，带上限校验。"""
    timeout_value = tool_arguments.get("timeout_s", DEFAULT_COMMAND_TIMEOUT_S)
    # bool 是 int 的子类，`True` 不该被当成 1 秒。
    if isinstance(timeout_value, bool) or not isinstance(timeout_value, (int, float)):
        raise ToolError("timeout_s 必须是数字")
    value = float(timeout_value)
    if not 1 <= value <= MAX_COMMAND_TIMEOUT_S:
        raise ToolError(f"timeout_s 必须在 1 到 {MAX_COMMAND_TIMEOUT_S:g} 之间，收到 {value:g}")
    return value


def make_shell_tool(
    root: str | Path = ".",
    approve: Approver | None = None,
    output_sink: OutputSink | None = None,
    command_policy: CommandPolicy | None = None,
    sandbox_mode: SandboxMode = "workspace-write",
) -> Shell:
    """建一个绑定工作区根与审批回调的 shell 工具。

    调用方不传 approve 时工具仍然可用，但每条命令都会被拒绝——这是有意的默认值：
    库不该在"没人看着"的时候静默执行任意命令。传 `output_sink` 才会把超长输出留一份副本
    （见 `tools/base.py` 的 `truncate_output`），不传就还是砍完即弃。
    传 `command_policy` 才有审批规则（allow 直接跑 / forbid 直接拒），不传则每条都问。
    传 `sandbox_mode` 决定 shell 命令怎么隔离（默认 workspace-write：工作区可写、其余只读、断网）。
    """
    return Shell(Workspace(root), approve, output_sink, command_policy, sandbox_mode)


__all__ = [
    "DEFAULT_COMMAND_TIMEOUT_S",
    "MAX_COMMAND_TIMEOUT_S",
    "Approver",
    "Shell",
    "make_shell_tool",
]
