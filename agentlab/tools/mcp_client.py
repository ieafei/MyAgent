"""MCP 客户端：JSON-RPC 2.0 帧 + 两种 transport（stdio / streamable HTTP）。

这个文件只做"跟一个 MCP server 说话"这一件事，三块：

    McpClient            门面：initialize → tools/list → tools/call
    _JsonRpcEngine        配对引擎：请求/响应配对，运行态全在它这里
    StdioTransport        spawn 子进程，stdin/stdout 上新行分隔的 JSON
    HttpTransport         POST JSON，按 Accept 头收 application/json 或 SSE

它**不知道 agentlab 存在**：不 import 工具协议、不知道工作区、不知道 CLI。
server 起不来、响应超时、协议不对版，都归成两类异常（见下），让上层决定怎么处理。
于是整个文件可以用一个假 MCP server（python 脚本）离线测通。

与 codex 对齐的语义（goal-and-design 8.1 第 4 条）：

- 协议版本只发 2025-03-26，server 回 2025-03-26 或 2024-11-05 都收。
- initialize 之后必须发 `notifications/initialized`，不发它很多 server 会卡住不干活。
- 错误分两类：连接/握手失败是 `McpStartupError`（server 级别的，上层决定
  optional 跳过还是 required 中止），单次工具调用失败是 `McpToolError`（工具级别的，
  回填给模型换路）。连接**中途**断裂 transport 只报内部的 `_ConnectionLost`，
  门面按阶段转：启动期（initialize / tools/list）转 McpStartupError，运行期
  （tools/call）转 McpToolError——transport 不知道调用方处于哪个阶段，只报事实。
  MCP 里 tools/call 出错有两种形态：JSON-RPC error 对象，或
  正常返回但 `isError: true`——后者不是协议错误，原样交给上层。

文件开头两条取舍：

1. **v1 只做 tools**。resources / prompts / elicitation / sampling 全部不做：发现
   server 主动发来请求（我们没订阅却收到带 id 的 JSON-RPC 请求），回 method-not-found，
   既不实现也不假装支持。收到的通知一律忽略（debug 日志留一行）。

2. **SSE 收到"带着匹配 id 的事件"就停**。2025-03-26 规范里 POST 的 SSE 响应
   发完即关；个别老 server 会保持连接开着推通知，v1 不订阅服务端通知，拿到自己
   要的那条响应就关闭连接，不陪它挂着。
"""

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

log = logging.getLogger("agentlab.mcp")

PROTOCOL_VERSION = "2025-03-26"
"""我们宣告支持的协议版本。server 回 2025-03-26 / 2024-11-05 都算协商成功。"""

CLIENT_NAME = "agentlab"
CLIENT_VERSION = "0.8.0"

_ACCEPTED_PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2024-11-05"})


# ---------------------------------------------------------------------------
# 错误
# ---------------------------------------------------------------------------


class McpStartupError(Exception):
    """server 起不来、握手失败、tools/list 失败——连接这一层就断了。

    它发生在"这个 server 能不能用"的层面，上层（mcp.py 的启动编排）按
    required / optional 决定是中止整个任务还是警告后跳过。
    """


class McpToolError(Exception):
    """一次 tools/call 的失败：JSON-RPC error 或协议错乱。

    这是"这一次调用没成"，模型可以换参数再试，所以消息会变成
    ToolResult.fail 的正文，而不是打进日志。
    """


class _ConnectionLost(Exception):
    """内部：transport 报"连接断了"用这个，门面按阶段转成两类公开异常。

    transport 不知道调用方处于哪个阶段（握手 / 拉工具 / 调工具），只报事实；
    McpClient 在启动期方法里转 McpStartupError、运行期方法里转 McpToolError。
    """


# ---------------------------------------------------------------------------
# JSON-RPC 帧
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _PendingRequest:
    """一个在途请求：response 到了就 set 这个 result_future。

    result_future 里放的是整个 result dict，不放响应元数据——拿到 result 就代表
    这次往返成功，error / 超时走各自的路径。
    """

    result_future: asyncio.Future[dict[str, Any]]
    method_name: str


def _build_request(method_name: str, params: Mapping[str, Any], request_id: int) -> dict[str, Any]:
    """把"调 server 的哪个方法 + 参数 + 单号"拼成一帧 JSON-RPC 请求消息。"""
    return {"jsonrpc": "2.0", "id": request_id, "method": method_name, "params": dict(params)}


def _is_response(message: Mapping[str, Any]) -> bool:
    return "id" in message and ("result" in message or "error" in message)


def _is_request(message: Mapping[str, Any]) -> bool:
    return "id" in message and "method" in message


class _JsonRpcEngine:
    """JSON-RPC 2.0 的请求/响应配对引擎：整个连接的运行态都住在这里。

    transport 不认识它，只认识两个回调：connect(on_message, on_disconnect)
    连上后返回发送函数（交给 bind_writer），之后收到的每条消息调 on_message、
    连接断了调 on_disconnect。这样 stdio 与 HTTP 的差别被压缩到
    "怎么把一行 JSON 送出去和接回来"，配对逻辑共用一份。
    """

    def __init__(self) -> None:
        self._next_id = 0
        self._pending_requests: dict[int, _PendingRequest] = {}
        self._writer: Callable[[Mapping[str, Any]], None] | None = None
        self._failure: Exception | None = None

    def bind_writer(self, send: Callable[[Mapping[str, Any]], None]) -> None:
        """transport 连好后注入发送函数。stdin 要等进程起来才能拿，所以不能放构造里。"""
        self._writer = send
        self._failure = None  # 重新连接：上一次断连的记录作废

    def fail_all(self, error: Exception) -> None:
        """连接断裂时把全部在途请求判失败，并记住断连原因。

        result_future 可能已经 done（调用方超时取消了它）：只动没完成的，
        set_exception 对已取消的 future 会抛 InvalidStateError。
        断连原因存进 self._failure：之后的新请求直接失败，不往死连接上写。
        本方法必须幂等：transport 的多个后台任务（watch / reader）可能先后
        都报一次断连，第二次进来簿子已空、只刷新 _failure。
        """
        self._failure = error
        for pending in self._pending_requests.values():
            if not pending.result_future.done():
                pending.result_future.set_exception(error)
        self._pending_requests.clear()

    def drop_abandoned(self, request_id: int) -> bool:
        """writer 发送前调用：调用方已经放弃的请求，清出 pending 并回报 True。

        调用方超时/取消只让 result_future 变成 done，pending 表里这条记录还在
        （响应迟到时由 _dispatch 消费）。这条消息若照样发出，server 会真的执行
        工具而模型只看到"超时"——副作用白跑一遍；清掉它，writer 跳过不发出。
        同时解决 pending 泄漏：被跳过的请求永远不会有响应来 pop 它。
        """
        pending = self._pending_requests.get(request_id)
        if pending is None or not pending.result_future.done():
            return False
        del self._pending_requests[request_id]
        return True

    def _raise_if_failed(self) -> None:
        """连接已断（fail_all 来过）之后，新发信一律直接失败，不往死连接上写。"""
        failure = self._failure
        if failure is not None:
            raise McpStartupError("MCP 连接已断开") from failure

    def _take_id(self) -> int:
        request_id = self._next_id
        self._next_id += 1
        return request_id

    async def request(self, method_name: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """发一个请求，等配对响应；error 和超时都在这层转成异常。

        超时不在这一层做：startup 有握手超时，tools/call 有工具超时，各自由
        调用方包 `asyncio.wait_for`——超时后 result_future 留在 pending 表里，等
        响应真的来了再被消费掉，不必担心悬挂（响应消息没匹配到 id 就进 `_dispatch` 兜底）。
        """
        self._raise_if_failed()
        # writer 检查放在登记 pending 之前：transport 未连接时不该留一条
        # 永远不会有响应的脏记录（connect 流程保证 bind_writer 先发生，
        # 这里只是让错误路径也不留垃圾）。
        if self._writer is None:
            raise RuntimeError("transport 未连接：先 bind_writer")
        request_id = self._take_id()
        result_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_requests[request_id] = _PendingRequest(
            result_future=result_future, method_name=method_name
        )
        self._writer(_build_request(method_name, params, request_id))
        return await result_future

    def notify(self, method_name: str, params: Mapping[str, Any] | None = None) -> None:
        """发一个通知：没有 id，server 不会回。`initialized` 就用它。"""
        self._raise_if_failed()
        if self._writer is None:
            raise RuntimeError("transport 未连接：先 bind_writer")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method_name}
        if params is not None:
            message["params"] = dict(params)
        self._writer(message)

    def _dispatch(self, message: Mapping[str, Any]) -> None:
        """把收到的一条消息送进三岔口：响应配对 / 请求回拒 / 通知忽略。"""
        if _is_response(message):
            pending = self._pending_requests.pop(message["id"], None)
            if pending is None:
                log.debug("收到没有在途请求的响应（已忽略）：id=%s", message.get("id"))
                return
            if pending.result_future.done():
                return  # 调用方已经超时放弃，这条迟到的响应没人要
            if "error" in message:
                pending.result_future.set_exception(
                    _make_tool_error(pending.method_name, message["error"])
                )
            else:
                pending.result_future.set_result(message["result"])
        elif _is_request(message):
            # v1 不订阅任何服务端能力：收到请求就回"方法不存在"，不假装支持。
            if self._writer is None:
                return  # 未接上 transport 就收到请求（正常不会发生）：忽略，不回
            self._writer(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        else:
            log.debug("忽略通知：%s", message.get("method"))


def _make_tool_error(method_name: str, error: Mapping[str, Any]) -> McpToolError:
    """把 JSON-RPC error 对象做成带方法名的 McpToolError。message 原文照搬，模型能看懂。"""
    return McpToolError(
        f"{method_name} 失败（{error.get('code', '?')}）：{error.get('message', '')}"
    )


# ---------------------------------------------------------------------------
# stdio transport
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StdioTransport:
    """spawn `command + args` 子进程，stdin/stdout 上跑新行分隔的 JSON。

    启动即连接：`await transport.connect(on_message, on_disconnect)` 把进程拉
    起来、返回发送函数交给配对层，然后起一个后台任务逐行读 stdout。MCP 的
    stdio 规范就是"每行一个完整 JSON 对象"，不需要内容长度头。

    三个字段记在 config 里：env 是**增量**（子进程继承本进程环境，再叠加），
    cwd 是工作目录——很多 npx server 得在指定目录跑才能找到 node_modules。
    """

    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None

    _process: asyncio.subprocess.Process | None = field(default=None, init=False, repr=False)
    _on_message: Callable[[Mapping[str, Any]], None] | None = field(
        default=None, init=False, repr=False
    )
    _on_disconnect: Callable[[Exception], None] | None = field(
        default=None, init=False, repr=False
    )
    _watch_task: asyncio.Task[None] = field(init=False, repr=False)
    _stderr_task: asyncio.Task[None] = field(init=False, repr=False)
    _reader_task: asyncio.Task[None] = field(init=False, repr=False)

    async def connect(
        self,
        on_message: Callable[[Mapping[str, Any]], None],
        on_disconnect: Callable[[Exception], None],
        should_send: Callable[[int], bool] | None = None,
    ) -> Callable[[Mapping[str, Any]], None]:
        """spawn 子进程、接好管道，返回发送函数（交给配对的 `bind_writer`）。

        之后每收到一条消息调 on_message、连接断（进程退出 / EOF）调
        on_disconnect。on_disconnect 可能被调多次（watch 和 reader 各报一次），
        实现必须幂等。spawn 失败是启动错误：直接抛，不调 on_disconnect。

        `should_send` 收下不用：stdio 的 send 是同步写入，入队即发出，不存在
        HTTP 那种"已入队未发出"的窗口。签名与 HttpTransport 对称是为了让
        McpClient 不用分类型接线。
        """
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        try:
            self._process = await asyncio.create_subprocess_exec(
                self.command,
                *self.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
                env={**os.environ, **self.env},
                # 新会话 = 新进程组：close 才能 killpg 连子孙进程一起杀。
                # npx 这类启动器会再 spawn 一个 node 子进程，只 kill 直接
                # 子进程的话孙进程还握着管道，reader 等不到 EOF，close 挂死。
                # POSIX only；本项目的目标是本地 Linux work agent（同 shell.py）。
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise McpStartupError(f"找不到命令 {self.command!r}（stdio MCP server）") from exc
        except PermissionError as exc:
            raise McpStartupError(f"没有权限执行 {self.command!r}（stdio MCP server）") from exc
        except OSError as exc:
            raise McpStartupError(f"启动 {self.command!r} 失败：{exc}") from exc

        assert self._process.stdin is not None and self._process.stdout is not None
        stdin = self._process.stdin  # 断言后捕获局部变量，闭包里类型才能收窄

        def send(message: Mapping[str, Any]) -> None:
            # engine 在 fail_all 之后不会再发信（_raise_if_failed 挡住）；这里只剩
            # 竞态窗口：进程刚死、fail_all 还没跑完，写管道抛 BrokenPipeError——
            # 转成分类好的 McpStartupError，别让调用方拿到裸异常。
            try:
                stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            except BrokenPipeError as exc:
                raise McpStartupError(
                    f"stdio MCP server {self.command!r} 已退出（写入失败）"
                ) from exc

        self._watch_task = asyncio.create_task(self._watch(), name=f"mcp-{self.command}-watch")
        self._stderr_task = asyncio.create_task(
            self._log_stderr(), name=f"mcp-{self.command}-stderr"
        )
        self._reader_task = asyncio.create_task(
            self._read_loop(), name=f"mcp-{self.command}-reader"
        )
        return send

    async def _watch(self) -> None:
        """进程自己退出（崩溃/被 kill）也要有人报出来：stdio server 挂了，
        等在上面的请求得拿到一个像样的错误，而不是永远挂着。"""
        assert self._process is not None
        returncode = await self._process.wait()
        error = _ConnectionLost(
            f"stdio MCP server {self.command!r} 进程退出（code={returncode}）"
        )
        assert self._on_disconnect is not None
        self._on_disconnect(error)

    async def _log_stderr(self) -> None:
        """持续读光 stderr：不读的话子进程写满管道缓冲会卡死。

        内容只在 debug 打出来——正常运行时 server 的 stderr 是噪声，
        排查起不来的问题时 -v 一开就有。
        """
        assert self._process is not None and self._process.stderr is not None
        async for line in self._process.stderr:
            text = line.decode(errors="replace").rstrip()
            log.debug("MCP server %s stderr：%.200s", self.command, text)

    async def _read_loop(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        try:
            async for line in self._process.stdout:
                try:
                    assert self._on_message is not None
                    self._on_message(json.loads(line))
                except json.JSONDecodeError:
                    log.warning(
                        "MCP server 输出了一行非法 JSON（已跳过）：%.100s",
                        line.decode(errors="replace"),
                    )
        except asyncio.CancelledError:
            return
        # 流结束（EOF）也说明 server 没了：把所有在途请求都判失败。
        assert self._on_disconnect is not None
        self._on_disconnect(_ConnectionLost(f"stdio MCP server {self.command!r} 连接中断"))

    async def close(self) -> None:
        """关连接：杀整个进程组、收后台任务。幂等，可重复调用。

        只 kill 直接子进程不够：npx 这类启动器会再 spawn 一个 node 子进程，
        它仍握着 stdout 管道，reader 永远等不到 EOF、gather 挂死。connect 时
        开了新进程组（start_new_session），这里 killpg 连子孙一起杀。
        """
        if self._process is None or self._process.returncode is not None:
            return
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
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

    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _on_message: Callable[[Mapping[str, Any]], None] | None = field(
        default=None, init=False, repr=False
    )
    _on_disconnect: Callable[[Exception], None] | None = field(
        default=None, init=False, repr=False
    )
    _should_send: Callable[[int], bool] | None = field(default=None, init=False, repr=False)
    _writer_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _outbox: asyncio.Queue[Mapping[str, Any]] = field(init=False, repr=False)

    async def connect(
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
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        headers = {"Accept": "application/json, text/event-stream", **self.http_headers}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"

        self._outbox = asyncio.Queue()

        def send(message: Mapping[str, Any]) -> None:
            # 网络写是异步的，但 _JsonRpcEngine 的发信是同步回调：
            # 把消息扔进写队列，由后台 writer 任务串行 POST，保证顺序。
            self._outbox.put_nowait(message)

        self._writer_task = asyncio.create_task(
            self._write_loop(headers), name="mcp-http-writer"
        )
        return send

    async def _write_loop(self, headers: dict[str, str]) -> None:
        assert self._client is not None  # connect() 里先建 client 再起这个任务
        while True:
            message = await self._outbox.get()
            # 发送前检查：排队等 POST 的间隙里调用方可能已超时放弃。放弃的
            # 请求不再发出（server 不会白执行）；通知（无 id）永远发。
            if "id" in message and self._should_send is not None:
                if not self._should_send(message["id"]):
                    log.info("[mcp] 已放弃的请求不发出：id=%s", message["id"])
                    continue
            try:
                response = await self._client.post(self.url, json=message, headers=headers)
            except httpx.HTTPError as exc:
                # 网络层失败：这个 server 的连接已经不可信，把所有在途请求判失败。
                # 报 _ConnectionLost，门面按调用阶段转成 McpStartupError / McpToolError。
                assert self._on_disconnect is not None
                self._on_disconnect(_ConnectionLost(f"HTTP MCP 请求失败：{exc}"))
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
                await self._parse_sse(response)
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
                        _ConnectionLost(f"HTTP MCP 返回非 JSON（HTTP {response.status_code}）")
                    )
                    continue
                assert self._on_message is not None
                self._on_message(payload)

    async def _parse_sse(self, response: Any) -> None:
        """SSE 流：逐行读 `data:` 事件，找到匹配在途请求的那条就返回。

        一次 POST 的 SSE 响应里最多一个带 id 的响应（我们的请求）；其余都是
        通知，忽略。读完整条流或拿到响应后关闭——规范（2025-03-26）要求
        server 发完就关，读完整条流不阻塞。
        """
        data_lines: list[str] = []
        async for line in response.aiter_lines():
            if line == "":
                if data_lines:
                    try:
                        message = json.loads("\n".join(data_lines))
                    except json.JSONDecodeError:
                        log.warning("SSE 事件不是 JSON（已跳过）：%.100s", "\n".join(data_lines))
                    else:
                        assert self._on_message is not None
                        self._on_message(message)
                        if _is_response(message):
                            return  # 拿到配对的响应就停，不等 server 关流
                    data_lines = []
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            # event:/id:/retry: 等字段不解析：v1 不订阅事件类型，只找响应。

    async def close(self) -> None:
        """关连接：停写任务、关 httpx client。幂等，可重复调用。

        writer 任务是 while True 循环，不 cancel 它会永远挂在事件循环上
        （REPL 是长驻进程，每次 run 漏一个任务）。cancel 后 client 上可能还
        有在途 POST，先 aclose 让它尽快终结，再收任务的尸。
        """
        if self._writer_task is not None:
            self._writer_task.cancel()
        if self._client is not None:
            await self._client.aclose()
        if self._writer_task is not None:
            task, self._writer_task = self._writer_task, None
            try:
                await task
            except asyncio.CancelledError:
                pass  # cancel 注入后任务可能卡在 await post / outbox.get() 上


# ---------------------------------------------------------------------------
# 门面：连接 → 初始化 → 工具
# ---------------------------------------------------------------------------


class McpClient:
    """一个已连接的 MCP server：initialize → tools/list → tools/call。

    握手与调用流程跟 codex 对齐：initialize 握手（带超时）→ 发 `notifications/initialized`
    → `tools/list` 拉工具 → 之后任意次 `tools/call`。每次 run 连接一次、用完断开，
    不跨 run 保持长连接。
    """

    def __init__(self, transport: StdioTransport | HttpTransport) -> None:
        self._engine = _JsonRpcEngine()
        self._transport = transport

    async def connect(self, *, startup_timeout: float = 10.0) -> dict[str, Any]:
        """连接 + 握手，返回 server 的 initialize result（serverInfo/capabilities 等）。

        startup_timeout 是握手超时，由 config 的 startup_timeout_sec 注入；
        tools/list 之后就算就绪。握手失败（超时 / 版本不匹配 / 中途断连）会
        先把 transport 关掉再抛 McpStartupError，不留半开的进程 / 连接，之后
        同一实例可以安全地再次 connect（重试）。
        """
        send = await self._transport.connect(
            on_message=self._engine._dispatch,
            on_disconnect=self._engine.fail_all,
            should_send=lambda request_id: not self._engine.drop_abandoned(request_id),
        )
        self._engine.bind_writer(send)
        # initialize 请求带 protocolVersion；server 会回它实际使用的版本。
        try:
            init = await asyncio.wait_for(
                self._engine.request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
                    },
                ),
                timeout=startup_timeout,
            )
        except TimeoutError as exc:
            await self._transport.close()
            raise McpStartupError(f"initialize 握手超时（超过 {startup_timeout:g} 秒）") from exc
        except _ConnectionLost as exc:
            await self._transport.close()
            raise McpStartupError(f"initialize 期间连接中断：{exc}") from exc
        server_version = init.get("protocolVersion")
        if server_version not in _ACCEPTED_PROTOCOL_VERSIONS:
            await self._transport.close()
            raise McpStartupError(
                f"协议版本不匹配：server 用 {server_version!r}，我们只支持 "
                f"{sorted(_ACCEPTED_PROTOCOL_VERSIONS)}"
            )
        # initialized 是通知不是请求：很多 server 在收到它之前不会处理 tools/list。
        self._engine.notify("notifications/initialized")
        return init

    async def list_tools(self, *, startup_timeout: float = 10.0) -> list[dict[str, Any]]:
        """拉工具列表，返回 MCP 原样的 tools 数组（name/description/inputSchema）。

        超时 / 中途断连都算"这个 server 发现不了工具"（server 级），抛
        McpStartupError；失败后连接是否可信由上层决定要不要 close。
        """
        try:
            result = await asyncio.wait_for(
                self._engine.request("tools/list", {}), timeout=startup_timeout
            )
        except TimeoutError as exc:
            raise McpStartupError(f"tools/list 超时（超过 {startup_timeout:g} 秒）") from exc
        except _ConnectionLost as exc:
            raise McpStartupError(f"tools/list 期间连接中断：{exc}") from exc
        return list(result.get("tools", []))

    async def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """调一个工具，返回 MCP 原样的 result（content 列表 + isError）。

        isError 是**结果的一部分**不是异常：工具说"这事没成"，模型需要看到它。
        JSON-RPC 层的错误（方法不存在、参数序列化失败）才抛 McpToolError。
        调用中途连接断了也是"这一次没成"（McpToolError）：模型可以换路，
        而不是把 server 级失败甩给上层编排。
        """
        params: dict[str, Any] = {"name": name, "arguments": dict(arguments)}
        try:
            return await self._engine.request("tools/call", params)
        except _ConnectionLost as exc:
            raise McpToolError(f"连接中断：{exc}") from exc

    async def close(self) -> None:
        await self._transport.close()


__all__ = [
    "McpClient",
    "McpStartupError",
    "McpToolError",
    "StdioTransport",
    "HttpTransport",
    "PROTOCOL_VERSION",
]
