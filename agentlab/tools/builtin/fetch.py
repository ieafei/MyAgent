"""文件 9：fetch 工具（GET 一个 URL，把文本拿回来）。

解决的问题：模型能读本地文件、能跑本地命令，但读不了网页和接口——用户说"看看这个
链接"，它只能回答"我无法访问网络"。
**不解决**：POST/PUT、登录态、cookie、JS 渲染、HTML 正文提取。这四件各自都是独立
的大问题，先只做"GET 一个 URL，把文本拿回来"。

四条边界，都在这个文件里说死：

1. **不需要审批。** 它没有本机副作用：不写文件、不起进程、不改状态。读一个公开网页
   和 `read_file` 同级。真正需要问人的是"拿回来的内容要不要执行"——那是 shell 的事。
2. **只发 GET，不带任何凭据。** 每次调用新建 client，不共享 cookie、不带 Authorization。
   模型不可能借这个工具把用户的登录态发到别处。
3. **协议白名单。** 只放 http/https。`file://` 能读本地任意文件、绕过整个工作区检查，
   `ftp://` 同理，一律拒。
4. **内网拦截（SSRF 防护）。** 这个工具不审批，模型可以把任意 URL 打向 localhost /
   内网网段 / 云 metadata（169.254.169.254），等于借 agent 当跳板打进用户网络。所以
   fetch 只放行公网地址：字面 IP 直接判网段，域名先解析、任何一条记录在内网就拒；
   重定向的每一跳也重新检查，跳转到内网同样被拦。不防蓄意的 DNS rebinding（解析
   通过后、httpx 建连时可能又解析到别的地址），那要自建 transport 钉死 IP 才补得上；
   8.5 的目标是挡明显的、无心的内网访问。

它也不是爬虫：不跟随 `<meta refresh>`、不执行 JS、不管 robots.txt。给一个 URL，拿一份
服务端直接返回的东西。
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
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

_BLOCKED_IPV4_NETWORKS = frozenset(
    {
        ipaddress.ip_network("0.0.0.0/8"),  # 本机网络
        ipaddress.ip_network("10.0.0.0/8"),  # RFC1918 私有
        ipaddress.ip_network("100.64.0.0/10"),  # CGNAT（Tailscale 也在里面）
        ipaddress.ip_network("127.0.0.0/8"),  # loopback
        ipaddress.ip_network("169.254.0.0/16"),  # link-local（云 metadata 端点）
        ipaddress.ip_network("172.16.0.0/12"),  # RFC1918 私有
        ipaddress.ip_network("192.168.0.0/16"),  # RFC1918 私有
    }
)
"""fetch 拒接的 IPv4 网段：一切「不是公网」的地址。"""

_BLOCKED_IPV6_NETWORKS = frozenset(
    {
        ipaddress.ip_network("::/128"),  # 未指定
        ipaddress.ip_network("::1/128"),  # loopback
        ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped，能当 v4 地址用，必须拦
        ipaddress.ip_network("fc00::/7"),  # ULA 私有
        ipaddress.ip_network("fe80::/10"),  # link-local
    }
)
"""fetch 拒接的 IPv6 网段。"""


class Fetch(Tool):
    name = "fetch"
    description = (
        "抓取一个网页或 API 的文本内容（只发 GET，不携带任何登录凭据）。"
        "返回状态码、content-type、最终 URL（跟随重定向后）和正文；"
        "正文超过 12000 字符会保留头尾并标注截断。"
        "状态码 >= 400 时正文仍是服务端返回的说明，可据此判断是地址错了还是服务端报错。"
        "二进制内容（图片、PDF、压缩包）只返回类型和大小，不返回正文。"
        "内网地址（localhost、10.* 等私有网段）会被拦截，只放行公网。"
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

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        url = _get_url_argument(tool_arguments)
        # 入口先拦一遍；重定向的每一跳由 event_hooks 里的钩子再拦（见 _reject_internal_hop）。
        _reject_internal_hostname(_extract_url_hostname(url))
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                # 连接单独给 10 秒：DNS/握手卡住时，不该把整个 15 秒耗在建连上。
                timeout=httpx.Timeout(DEFAULT_TIMEOUT_S, connect=10.0),
                headers={"User-Agent": _USER_AGENT},
                event_hooks={"request": [_reject_internal_hop]},
            ) as http_client:
                async with http_client.stream("GET", url) as response:
                    body_bytes, body_limit_reached = await _read_limited_body(response)
                    status = response.status_code
                    content_type = response.headers.get("content-type", "")
                    charset = response.charset_encoding or "utf-8"
                    final_url = str(response.url)
        except httpx.TimeoutException:
            return ToolResult.fail(
                f"请求超时（{DEFAULT_TIMEOUT_S:g} 秒）：{url}\n"
                "站点太慢或地址不通。换一个源，或用 shell 的 curl 单独排查。"
            )
        except httpx.InvalidURL as caught_error:
            return ToolResult.fail(f"URL 不合法：{url}（{caught_error}）")
        except httpx.RequestError as caught_error:
            # from exc 不在这里：模型不需要 traceback，具体原因写进消息就够排查。
            return ToolResult.fail(
                f"请求失败：{url}（{type(caught_error).__name__}: {caught_error}）"
            )

        response_header = _format_header(
            status, content_type, len(body_bytes), body_limit_reached, final_url, url
        )

        if not _is_text_content_type(content_type):
            return ToolResult.fail(
                f"{response_header}\n这是二进制内容，fetch 只回文本正文。"
                "要把文件存下来，请用 shell（例如 curl -o 文件名 URL）。"
            )

        decoded_body = _decode_body(body_bytes, charset)
        if not decoded_body.strip():
            return ToolResult(
                content=f"{response_header}\n（响应正文为空）",
                is_error=status >= 400,
            )

        # 网页的结论通常在开头（标题、摘要），头多留一点比尾巴值钱。
        displayed_body, output_truncated = truncate_output(
            decoded_body,
            FETCH_MAX_OUTPUT_CHARS,
            head_ratio=0.6,
            output_sink=self._output_sink,
            label=self.name,
        )
        content = f"{response_header}\n----\n{displayed_body}"
        if output_truncated:
            content += (
                f"\n\n[正文已截断：只保留头尾共 {FETCH_MAX_OUTPUT_CHARS} 字符。"
                "需要更多内容请用 shell 的 curl 把原文存到工作区再 read_file。]"
            )
        return ToolResult(content=content, is_error=status >= 400, truncated=output_truncated)


async def _read_limited_body(response: httpx.Response) -> tuple[bytes, bool]:
    """读到 MAX_BODY_BYTES 就停，返回 (字节, 是否被砍)。

    `aiter_bytes()` 给的是**解压后**的字节，所以这里限制的是"真的要放进 prompt 的量"，
    而不是线路上压过的量。逐块累计，超出的那一段只取需要的前缀——不整段缓存再切。
    """
    chunks: list[bytes] = []
    bytes_read = 0
    async for chunk in response.aiter_bytes():
        remaining_bytes = MAX_BODY_BYTES - bytes_read
        if len(chunk) > remaining_bytes:
            chunks.append(chunk[:remaining_bytes])
            return b"".join(chunks), True
        chunks.append(chunk)
        bytes_read += len(chunk)
    return b"".join(chunks), False


def _format_header(
    status: int,
    content_type: str,
    body_size_bytes: int,
    body_limit_reached: bool,
    final_url: str,
    requested_url: str,
) -> str:
    """结果头：三行以内说清"拿到了什么"，正文之前先把元信息给模型。

    重定向只在真的跳转时单独列一行：`final_url` 与请求地址不同，模型才知道自己看的
    是跳转后的页面（很多短链、登录墙都靠这个）。
    """
    media_type = content_type.split(";", 1)[0].strip() or "未知类型"
    size_text = (
        f"超过 {MAX_BODY_BYTES} 字节，已截断" if body_limit_reached else f"{body_size_bytes} 字节"
    )
    status_line = f"status={status} · {media_type} · {size_text}"
    if final_url != requested_url:
        return f"{status_line}\nurl：{final_url}"
    return status_line


def _is_text_content_type(content_type: str) -> bool:
    """按 content-type 判断能不能当文本读。

    缺 content-type 时按文本处理：`errors="replace"` 兜底，最坏是几个乱码字符，
    比直接说"我判断不了"更有用。
    """
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not media_type:
        return True
    if media_type.startswith("text/"):
        return True
    if media_type.endswith(_TEXTUAL_SUFFIXES):
        return True
    return media_type in _TEXTUAL_TYPES


def _decode_body(body: bytes, charset: str) -> str:
    """按声明的字符集解码，认不出来就退回 UTF-8。

    `errors="replace"` 而不是抛异常：服务端声明 gbk 却混进一段 UTF-8 的情况很常见，
    为此整页失败不值得，替换几个字符后模型仍能读懂九成。
    """
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _get_url_argument(tool_arguments: Mapping[str, object]) -> str:
    """取 url，并挡掉协议越界——这是本文件的第一道安全边界。

    `file://` 必须在这里拒：它能让模型读到工作区外的任意文件，等于绕开 `Workspace`
    的全部检查，且这个工具**不经过审批**。第二道边界是内网拦截：`run()` 接着调
    `_reject_internal_hostname`，重定向的每一跳由钩子 `_reject_internal_hop` 兜住。
    """
    url_value = tool_arguments.get("url")
    if not isinstance(url_value, str) or not url_value.strip():
        raise ToolError("url 必须是非空字符串")
    url = url_value.strip()
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme not in {"http", "https"}:
        raise ToolError(
            f"只支持 http/https，收到 {scheme or '无协议'}：{url}\n"
            "读本地文件请用 read_file，下载文件请用 shell。"
        )
    return url


def _extract_url_hostname(url: str) -> str:
    """从 URL 里取主机名（IPv6 去括号、去端口）。缺主机名或 URL 畸形时报 ToolError。

    本文件里所有需要"主机名"的地方都走这一个函数：入口检查与重定向钩子共用同一套
    解析，不会出现两处对 IPv6 括号、端口处理理解不一致。
    """
    try:
        hostname = urllib.parse.urlsplit(url).hostname
    except ValueError as caught_error:
        raise ToolError(f"URL 不合法：{url}（{caught_error}）") from None
    if not hostname:
        raise ToolError(f"URL 缺少主机名：{url}")
    return hostname


def _is_internal_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """判断一个 IP 是否落在 `_BLOCKED_*_NETWORKS` 里。

    网段写死成两张常量表而不是用 `is_private` 之类的属性：属性的语义随 Python 版本
    变过（3.13 起 `is_private` 才按 IANA 特殊注册表扩展），安全边界不能依赖解释器版本。
    """
    blocked_networks = (
        _BLOCKED_IPV6_NETWORKS
        if isinstance(address, ipaddress.IPv6Address)
        else _BLOCKED_IPV4_NETWORKS
    )
    return any(address in network for network in blocked_networks)


def _resolve_hostname_addresses(
    hostname: str,
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    """解析域名，返回全部 A/AAAA 记录（去重）。解析失败返回空元组。

    空元组代表"我们判不了"，不是"安全"：判不了就交给 httpx 自己去连，连不上自然报
    连接错误。我们的职责是挡掉"解析出来明确在内网"的情况。glibc 的 getaddrinfo 对
    全数字主机名按 inet_aton 规则解析，所以 `127.1`、`2130706433` 这类字面 IP 的
    简写形式也会在这里现形，进不到 httpx。
    """
    try:
        address_infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return ()
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for address_info in address_infos:
        address = ipaddress.ip_address(address_info[4][0])
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def _reject_internal_hostname(hostname: str) -> None:
    """字面 IP 直接判网段；域名先解析、只要有一条记录在内网就拒绝。

    名字带 reject：通过就什么都不做，命中就抛 `ToolError` 中止本次请求。
    域名同时有公网和内网记录（例如公司分域名 DNS）时按保守处理：有一条例内网就拒，
    SSRF 场景下宁可误伤也不放过。
    """
    try:
        literal_address = ipaddress.ip_address(hostname)
    except ValueError:
        addresses = _resolve_hostname_addresses(hostname)
    else:
        addresses = (literal_address,)
    internal_addresses = [address for address in addresses if _is_internal_address(address)]
    if internal_addresses:
        raise ToolError(
            f"已拦截内网地址：{hostname}"
            f"（{', '.join(str(address) for address in internal_addresses)}）\n"
            "fetch 只访问公网 http/https，防止模型把 agent 当跳板打进内网（SSRF）。\n"
            "要访问内网接口，请用 shell 的 curl，在你自己确认之后执行。"
        )


async def _reject_internal_hop(request: httpx.Request) -> None:
    """httpx 的 request 事件钩子：对**每一个**待发请求（含重定向的每一跳）做内网检查。

    入口 URL 在 `run()` 里已查过一次，这里兜的是重定向：httpx 0.28 对每一跳都会
    await 一次 request 钩子（`_send_handling_redirects`），钩子里抛异常就中止该跳。
    必须 async：AsyncClient 无条件 await 钩子，同步钩子会 TypeError。
    """
    _reject_internal_hostname(_extract_url_hostname(str(request.url)))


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
