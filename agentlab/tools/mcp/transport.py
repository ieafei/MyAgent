"""MCP 传输层。stdio 按行收发 JSON，HTTP 处理 JSON 和 SSE 响应。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from .errors import ConnectionLost, McpStartupError
from .jsonrpc import is_response

log = logging.getLogger("agentlab.mcp")


@dataclass(slots=True)
class StdioTransport:
    """spawn `command + command_arguments` 子进程，stdin/stdout 上跑新行分隔的 JSON。

    启动即连接：`await transport.open_connection(on_message, on_disconnect)` 把进程拉
    起来、返回发送函数交给配对层，然后起一个后台任务逐行读 stdout。MCP 的
    stdio 规范就是"每行一个完整 JSON 对象"，不需要内容长度头。

    三个字段记在 config 里：env 是**增量**（子进程继承本进程环境，再叠加），
    cwd 是工作目录——很多 npx server 得在指定目录跑才能找到 node_modules。
    """

    command: str
    command_arguments: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None

    _server_process: asyncio.subprocess.Process | None = field(default=None, init=False, repr=False)
    _on_message: Callable[[Mapping[str, Any]], None] | None = field(
        default=None, init=False, repr=False
    )
    _on_disconnect: Callable[[Exception], None] | None = field(default=None, init=False, repr=False)
    _watch_task: asyncio.Task[None] = field(init=False, repr=False)
    _stderr_task: asyncio.Task[None] = field(init=False, repr=False)
    _reader_task: asyncio.Task[None] = field(init=False, repr=False)

    async def open_connection(
        self,
        on_message: Callable[[Mapping[str, Any]], None],
        on_disconnect: Callable[[Exception], None],
        should_send: Callable[[int], bool] | None = None,
    ) -> Callable[[Mapping[str, Any]], None]:
        """spawn 子进程、接好管道，返回发送函数（交给配对的 `bind_writer`）。

        之后每收到一条消息调 on_message、连接断（进程退出 / EOF）调
        on_disconnect。on_disconnect 可能被调多次（watch 和 reader 各报一次），
        实现必须幂等。spawn 失败是启动错误：直接抛，不调 on_disconnect。

        `should_send` 收下不用：stdio 的 send_message 是同步写入，入队即发出，不存在
        HTTP 那种"已入队未发出"的窗口。签名与 HttpTransport 对称是为了让
        McpClient 不用分类型接线。
        """
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        try:
            self._server_process = await asyncio.create_subprocess_exec(
                self.command,
                *self.command_arguments,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
                env={**os.environ, **self.env},
                # 新会话 = 新进程组：close_connection 才能 killpg 连子孙进程一起杀。
                # npx 这类启动器会再 spawn 一个 node 子进程，只 kill 直接
                # 子进程的话孙进程还握着管道，reader 等不到 EOF，close_connection 挂死。
                # POSIX only；本项目的目标是本地 Linux work agent（同 shell.py）。
                start_new_session=True,
            )
        except FileNotFoundError as caught_error:
            raise McpStartupError(
                f"找不到命令 {self.command!r}（stdio MCP server）"
            ) from caught_error
        except PermissionError as caught_error:
            raise McpStartupError(
                f"没有权限执行 {self.command!r}（stdio MCP server）"
            ) from caught_error
        except OSError as caught_error:
            raise McpStartupError(f"启动 {self.command!r} 失败：{caught_error}") from caught_error

        assert self._server_process.stdin is not None and self._server_process.stdout is not None
        stdin = self._server_process.stdin  # 断言后捕获局部变量，闭包里类型才能收窄

        def send_message(message: Mapping[str, Any]) -> None:
            # engine 在 fail_all 之后不会再发信（_raise_if_failed 挡住）；这里只剩
            # 竞态窗口：进程刚死、fail_all 还没跑完，写管道抛 BrokenPipeError——
            # 转成分类好的 McpStartupError，别让调用方拿到裸异常。
            try:
                stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            except BrokenPipeError as caught_error:
                raise McpStartupError(
                    f"stdio MCP server {self.command!r} 已退出（写入失败）"
                ) from caught_error

        self._watch_task = asyncio.create_task(
            self._watch_process_exit(), name=f"mcp-{self.command}-watch"
        )
        self._stderr_task = asyncio.create_task(
            self._log_stderr(), name=f"mcp-{self.command}-stderr"
        )
        self._reader_task = asyncio.create_task(
            self._read_stdout_messages(), name=f"mcp-{self.command}-reader"
        )
        return send_message

    async def _watch_process_exit(self) -> None:
        """进程自己退出（崩溃/被 kill）也要有人报出来：stdio server 挂了，
        等在上面的请求得拿到一个像样的错误，而不是永远挂着。"""
        assert self._server_process is not None
        returncode = await self._server_process.wait()
        error = ConnectionLost(f"stdio MCP server {self.command!r} 进程退出（code={returncode}）")
        assert self._on_disconnect is not None
        self._on_disconnect(error)

    async def _log_stderr(self) -> None:
        """持续读光 stderr：不读的话子进程写满管道缓冲会卡死。

        内容只在 debug 打出来——正常运行时 server 的 stderr 是噪声，
        排查起不来的问题时 -v 一开就有。
        """
        assert self._server_process is not None and self._server_process.stderr is not None
        async for stderr_line in self._server_process.stderr:
            text = stderr_line.decode(errors="replace").rstrip()
            log.debug("MCP server %s stderr：%.200s", self.command, text)

    async def _read_stdout_messages(self) -> None:
        assert self._server_process is not None and self._server_process.stdout is not None
        try:
            async for stdout_line in self._server_process.stdout:
                try:
                    assert self._on_message is not None
                    self._on_message(json.loads(stdout_line))
                except json.JSONDecodeError:
                    log.warning(
                        "MCP server 输出了一行非法 JSON（已跳过）：%.100s",
                        stdout_line.decode(errors="replace"),
                    )
        except asyncio.CancelledError:
            return
        # 流结束（EOF）也说明 server 没了：把所有在途请求都判失败。
        assert self._on_disconnect is not None
        self._on_disconnect(ConnectionLost(f"stdio MCP server {self.command!r} 连接中断"))

    async def close_connection(self) -> None:
        """关连接：杀整个进程组、收后台任务。幂等，可重复调用。

        只 kill 直接子进程不够：npx 这类启动器会再 spawn 一个 node 子进程，
        它仍握着 stdout 管道，reader 永远等不到 EOF、gather 挂死。open_connection 时
        开了新进程组（start_new_session），这里 killpg 连子孙一起杀。
        """
        if self._server_process is None or self._server_process.returncode is not None:
            return
        try:
            os.killpg(self._server_process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # 进程组已经没了
        await asyncio.gather(
            self._watch_task, self._reader_task, self._stderr_task, return_exceptions=True
        )


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class HttpTransport:
    """streamable HTTP：每个请求 POST 一段 JSON，响应是 JSON 或 SSE。

    规范要点（2025-03-26）：
    - 必须发 `Accept: application/json, text/event-stream`；
    - server 回 `Mcp-Session-Id` 头，之后每个请求都要原样带上；
    - `application/json` 响应就是普通 JSON-RPC 响应；`text/event-stream`
      响应是一条或多条 `data:` 事件，我们找到带匹配 id 的那条就停。
    - bearer token（可选）随每次请求带 Authorization 头，简单且兼容面广。
    """

    url: str
    bearer_token: str | None = None
    http_headers: dict[str, str] = field(default_factory=dict)

    _http_client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _on_message: Callable[[Mapping[str, Any]], None] | None = field(
        default=None, init=False, repr=False
    )
    _on_disconnect: Callable[[Exception], None] | None = field(default=None, init=False, repr=False)
    _should_send: Callable[[int], bool] | None = field(default=None, init=False, repr=False)
    _writer_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _outgoing_messages: asyncio.Queue[Mapping[str, Any]] = field(init=False, repr=False)

    async def open_connection(
        self,
        on_message: Callable[[Mapping[str, Any]], None],
        on_disconnect: Callable[[Exception], None],
        should_send: Callable[[int], bool] | None = None,
    ) -> Callable[[Mapping[str, Any]], None]:
        """建 httpx client、起写队列任务，返回发送函数（交给配对的 `bind_writer`）。

        之后每收到一条消息调 on_message、网络断（HTTP 错误）调 on_disconnect。
        on_disconnect 可能被调多次（每次 POST 失败都报一次），实现必须幂等。

        `should_send` 是发送前检查：消息入队后、POST 之前调用，返回 False 的
        跳过不发出。等待的间隙里调用方可能已经超时放弃——已放弃的请求照发
        等于让 server 白执行一遍（模型看到的是"超时"，会换参数重试）。
        """
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._should_send = should_send
        # 60s 是网络层的硬上限；真正的工具超时由 registry 按 tool_timeout_s 包
        # asyncio.wait_for，到这里时调用已经被取消了。
        self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        headers = {"Accept": "application/json, text/event-stream", **self.http_headers}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"

        self._outgoing_messages = asyncio.Queue()

        def send_message(message: Mapping[str, Any]) -> None:
            # 网络写是异步的，但 JsonRpcEngine 的发信是同步回调：
            # 把消息扔进写队列，由后台 writer 任务串行 POST，保证顺序。
            self._outgoing_messages.put_nowait(message)

        self._writer_task = asyncio.create_task(
            self._send_queued_messages(headers), name="mcp-http-writer"
        )
        return send_message

    async def _send_queued_messages(self, headers: dict[str, str]) -> None:
        assert self._http_client is not None  # open_connection() 里先建 client 再起这个任务
        while True:
            message = await self._outgoing_messages.get()
            # 发送前检查：排队等 POST 的间隙里调用方可能已超时放弃。放弃的
            # 请求不再发出（server 不会白执行）；通知（无 id）永远发。
            if "id" in message and self._should_send is not None:
                if not self._should_send(message["id"]):
                    log.info("[mcp] 已放弃的请求不发出：id=%s", message["id"])
                    continue
            try:
                response = await self._http_client.post(self.url, json=message, headers=headers)
            except httpx.HTTPError as caught_error:
                # 网络层失败：这个 server 的连接已经不可信，把所有在途请求判失败。
                # 报 ConnectionLost，门面按调用阶段转成 McpStartupError / McpToolError。
                assert self._on_disconnect is not None
                self._on_disconnect(ConnectionLost(f"HTTP MCP 请求失败：{caught_error}"))
                continue
            if "mcp-session-id" in response.headers:
                # 会话 id 只取一次；后续请求带上它。取不到就每次都是新会话（规范要求回传）。
                headers["Mcp-Session-Id"] = response.headers["mcp-session-id"]
            if "id" not in message:
                # 通知（initialized 等）的响应按规范是 202/204 空 body：没有可
                # 配对的响应，读光 body 让连接可复用，不解析内容。
                await response.aread()
                continue
            content_type = response.headers.get("content-type", "")
            if "text/event-stream" in content_type:
                await self._parse_sse_response(response)
            else:
                # application/json 或别的：当 JSON 响应处理。
                try:
                    payload = response.json()
                except json.JSONDecodeError:
                    log.warning(
                        "HTTP MCP 返回非 JSON（状态 %s）：%.100s",
                        response.status_code,
                        response.text[:100],
                    )
                    assert self._on_disconnect is not None
                    self._on_disconnect(
                        ConnectionLost(f"HTTP MCP 返回非 JSON（HTTP {response.status_code}）")
                    )
                    continue
                assert self._on_message is not None
                self._on_message(payload)

    async def _parse_sse_response(self, response: Any) -> None:
        """SSE 流：逐行读 `data:` 事件，找到匹配在途请求的那条就返回。

        一次 POST 的 SSE 响应里最多一个带 id 的响应（我们的请求）；其余都是
        通知，忽略。读完整条流或拿到响应后关闭——规范（2025-03-26）要求
        server 发完就关，读完整条流不阻塞。
        """
        data_lines: list[str] = []
        async for sse_line in response.aiter_lines():
            if sse_line == "":
                if data_lines:
                    try:
                        message = json.loads("\n".join(data_lines))
                    except json.JSONDecodeError:
                        log.warning("SSE 事件不是 JSON（已跳过）：%.100s", "\n".join(data_lines))
                    else:
                        assert self._on_message is not None
                        self._on_message(message)
                        if is_response(message):
                            return  # 拿到配对的响应就停，不等 server 关流
                    data_lines = []
                continue
            if sse_line.startswith("data:"):
                data_lines.append(sse_line[5:].lstrip())
            # event:/id:/retry: 等字段不解析：v1 不订阅事件类型，只找响应。

    async def close_connection(self) -> None:
        """关连接：停写任务、关 httpx client。幂等，可重复调用。

        writer 任务是 while True 循环，不 cancel 它会永远挂在事件循环上
        （REPL 是长驻进程，每次 run 漏一个任务）。cancel 后 client 上可能还
        有在途 POST，先 aclose 让它尽快终结，再收任务的尸。
        """
        if self._writer_task is not None:
            self._writer_task.cancel()
        if self._http_client is not None:
            await self._http_client.aclose()
        if self._writer_task is not None:
            task, self._writer_task = self._writer_task, None
            try:
                await task
            except asyncio.CancelledError:
                pass  # cancel 注入后任务可能卡在 await post / outbox.get() 上
