"""文件 9：fetch 工具（GET 一个 URL，把文本拿回来）。

解决的问题：模型能读本地文件、能跑本地命令，但读不了网页和接口——用户说"看看这个
链接"，它只能回答"我无法访问网络"。
**不解决**：POST/PUT、登录态、cookie、JS 渲染、HTML 正文提取。这四件各自都是独立
的大问题，先只做"GET 一个 URL，把文本拿回来"。

三条边界，都在这个文件里说死：

1. **不需要审批。** 它没有本机副作用：不写文件、不起进程、不改状态。读一个公开网页
   和 `read_file` 同级。真正需要问人的是"拿回来的内容要不要执行"——那是 shell 的事。
2. **只发 GET，不带任何凭据。** 每次调用新建 client，不共享 cookie、不带 Authorization。
   模型不可能借这个工具把用户的登录态发到别处。
3. **协议白名单。** 只放 http/https。`file://` 能读本地任意文件、绕过整个工作区检查，
   `ftp://` 同理，一律拒。

它也不是爬虫：不跟随 `<meta refresh>`、不执行 JS、不管 robots.txt。给一个 URL，拿一份
服务端直接返回的东西。
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from agentlab.tools.base import OutputSink, Tool, ToolError, ToolResult, truncate_output

DEFAULT_TIMEOUT_S = 15.0
"""这次请求最多等多久（含连接）。网页 15 秒没开始回，多半是该换个源，而不是继续等。

这是**请求**超时；registry 包住整个工具调用的 30 秒是另一回事（见 `Tool.tool_timeout_s`）。
两者相差一倍：留给"读完 512 KB 正文"一点余量，但又不至于让主循环被一个慢站拖住太久。
"""

MAX_BODY_BYTES = 512_000
"""最多读多少**解压后**的响应字节。

先限字节再限字符：一个 20 MB 的页面在 `response.text` 那一步就已经进内存了，事后再
截断等于带宽和内存都白花。512 KB 足够装下一个长文档，又不至于把上下文预算挤爆。
"""

FETCH_MAX_OUTPUT_CHARS = 12_000
"""回填给模型的字符上限。

比 fs 的 24k 保守：网页里导航栏、广告、内联 CSS 能占掉一半，真正的正文往往只有几 KB。
"""

_USER_AGENT = "agentlab-fetch/0.1"
"""带一个明确身份。默认的 `python-httpx/...` 会被不少站点直接 403。"""

_TEXTUAL_SUFFIXES = ("+json", "+xml")
"""结构化文本的 MIME 后缀，如 `application/problem+json`。"""

_TEXTUAL_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/ecmascript",
        "application/x-ndjson",
        "application/x-www-form-urlencoded",
    }
)
"""没有 `text/` 前缀、但确实是文本的常见类型。其余（image/*、application/pdf、
application/zip）一律当二进制，不把乱码塞进 prompt。"""


class Fetch(Tool):
    name = "fetch"
    description = (
        "抓取一个网页或 API 的文本内容（只发 GET，不携带任何登录凭据）。"
        "返回状态码、content-type、最终 URL（跟随重定向后）和正文；"
        "正文超过 12000 字符会保留头尾并标注截断。"
        "状态码 >= 400 时正文仍是服务端返回的说明，可据此判断是地址错了还是服务端报错。"
        "二进制内容（图片、PDF、压缩包）只返回类型和大小，不返回正文。"
        "写文件、执行命令请用 shell。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "完整 URL，必须带 http:// 或 https:// 前缀。",
            },
        },
        "required": ["url"],
    }

    def __init__(self, output_sink: OutputSink | None = None) -> None:
        # fetch 本身不写工作区；落盘只是让被砍掉的正文还能读回来（见 tools/base.py）。
        self._output_sink = output_sink

    async def run(self, args: Mapping[str, object]) -> ToolResult:
        url = _get_url_arg(args)
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                # 连接单独给 10 秒：DNS/握手卡住时，不该把整个 15 秒耗在建连上。
                timeout=httpx.Timeout(DEFAULT_TIMEOUT_S, connect=10.0),
                headers={"User-Agent": _USER_AGENT},
            ) as client:
                async with client.stream("GET", url) as response:
                    body, cut = await _read_limited(response)
                    status = response.status_code
                    content_type = response.headers.get("content-type", "")
                    charset = response.charset_encoding or "utf-8"
                    final_url = str(response.url)
        except httpx.TimeoutException:
            return ToolResult.fail(
                f"请求超时（{DEFAULT_TIMEOUT_S:g} 秒）：{url}\n"
                "站点太慢或地址不通。换一个源，或用 shell 的 curl 单独排查。"
            )
        except httpx.InvalidURL as exc:
            return ToolResult.fail(f"URL 不合法：{url}（{exc}）")
        except httpx.RequestError as exc:
            # from exc 不在这里：模型不需要 traceback，具体原因写进消息就够排查。
            return ToolResult.fail(f"请求失败：{url}（{type(exc).__name__}: {exc}）")

        head = _format_header(status, content_type, len(body), cut, final_url, url)

        if not _looks_textual(content_type):
            return ToolResult.fail(
                f"{head}\n这是二进制内容，fetch 只回文本正文。"
                "要把文件存下来，请用 shell（例如 curl -o 文件名 URL）。"
            )

        text = _decode(body, charset)
        if not text.strip():
            return ToolResult(
                content=f"{head}\n（响应正文为空）",
                is_error=status >= 400,
            )

        # 网页的结论通常在开头（标题、摘要），头多留一点比尾巴值钱。
        fitted, truncated = truncate_output(
            text,
            FETCH_MAX_OUTPUT_CHARS,
            head_ratio=0.6,
            output_sink=self._output_sink,
            label=self.name,
        )
        content = f"{head}\n----\n{fitted}"
        if truncated:
            content += (
                f"\n\n[正文已截断：只保留头尾共 {FETCH_MAX_OUTPUT_CHARS} 字符。"
                "需要更多内容请用 shell 的 curl 把原文存到工作区再 read_file。]"
            )
        return ToolResult(content=content, is_error=status >= 400, truncated=truncated)


async def _read_limited(response: httpx.Response) -> tuple[bytes, bool]:
    """读到 MAX_BODY_BYTES 就停，返回 (字节, 是否被砍)。

    `aiter_bytes()` 给的是**解压后**的字节，所以这里限制的是"真的要放进 prompt 的量"，
    而不是线路上压过的量。逐块累计，超出的那一段只取需要的前缀——不整段缓存再切。
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        room = MAX_BODY_BYTES - total
        if len(chunk) > room:
            chunks.append(chunk[:room])
            return b"".join(chunks), True
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks), False


def _format_header(
    status: int,
    content_type: str,
    size: int,
    cut: bool,
    final_url: str,
    requested_url: str,
) -> str:
    """结果头：三行以内说清"拿到了什么"，正文之前先把元信息给模型。

    重定向只在真的跳转时单独列一行：`final_url` 与请求地址不同，模型才知道自己看的
    是跳转后的页面（很多短链、登录墙都靠这个）。
    """
    kind = content_type.split(";", 1)[0].strip() or "未知类型"
    size_text = f"超过 {MAX_BODY_BYTES} 字节，已截断" if cut else f"{size} 字节"
    line = f"status={status} · {kind} · {size_text}"
    if final_url != requested_url:
        return f"{line}\nurl：{final_url}"
    return line


def _looks_textual(content_type: str) -> bool:
    """按 content-type 判断能不能当文本读。

    缺 content-type 时按文本处理：`errors="replace"` 兜底，最坏是几个乱码字符，
    比直接说"我判断不了"更有用。
    """
    kind = content_type.split(";", 1)[0].strip().lower()
    if not kind:
        return True
    if kind.startswith("text/"):
        return True
    if kind.endswith(_TEXTUAL_SUFFIXES):
        return True
    return kind in _TEXTUAL_TYPES


def _decode(body: bytes, charset: str) -> str:
    """按声明的字符集解码，认不出来就退回 UTF-8。

    `errors="replace"` 而不是抛异常：服务端声明 gbk 却混进一段 UTF-8 的情况很常见，
    为此整页失败不值得，替换几个字符后模型仍能读懂九成。
    """
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _get_url_arg(args: Mapping[str, object]) -> str:
    """取 url，并在发请求前挡掉协议越界。

    `file://` 必须在这里拒：它能让模型读到工作区外的任意文件，等于绕开 `Workspace`
    的全部检查，且这个工具**不经过审批**。这是本文件唯一的安全边界，不能挪到别处。
    """
    raw = args.get("url")
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("url 必须是非空字符串")
    url = raw.strip()
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme not in {"http", "https"}:
        raise ToolError(
            f"只支持 http/https，收到 {scheme or '无协议'}：{url}\n"
            "读本地文件请用 read_file，下载文件请用 shell。"
        )
    return url


def make_fetch_tool(output_sink: OutputSink | None = None) -> Fetch:
    """建一个 fetch 工具。

    不收工作区、不收审批回调：它只发请求，构造参数里没有 root 就是"这个工具不越权"的
    说明。`output_sink` 只决定超长正文要不要在工作区留一份副本，不改变它读什么。
    """
    return Fetch(output_sink)


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "MAX_BODY_BYTES",
    "FETCH_MAX_OUTPUT_CHARS",
    "Fetch",
    "make_fetch_tool",
]
