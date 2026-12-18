"""MCP 启动、调用与连接中断的错误类型。"""


class McpStartupError(Exception):
    """server 起不来、握手失败、tools/list 失败——连接这一层就断了。

    它发生在"这个 server 能不能用"的层面，上层（manager.py 的启动编排）按
    required / optional 决定是中止整个任务还是警告后跳过。
    """


class McpToolError(Exception):
    """一次 tools/call 的失败：JSON-RPC error 或协议错乱。

    这是"这一次调用没成"，模型可以换参数再试，所以消息会变成
    ToolResult.fail 的正文，而不是打进日志。
    """


class ConnectionLost(Exception):
    """内部：transport 报"连接断了"用这个，门面按阶段转成两类公开异常。

    transport 不知道调用方处于哪个阶段（握手 / 拉工具 / 调工具），只报事实；
    McpClient 在启动期方法里转 McpStartupError、运行期方法里转 McpToolError。
    """
