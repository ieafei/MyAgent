"""core：agent 的内核——数据契约、文本工具、过程事件、上下文预算、主循环。

这些原本散在 `agentlab/` 顶层，收进一个包后，外层只剩 `__init__.py` 和五个子包
（`assembly` / `cli` / `llm` / `storage` / `tools`）。分层自底向上：

    types / textutil              零依赖，最底层
    events / context               只依赖 types
    agent                          主循环，把上面串起来，并依赖 llm / tools

注意：`agent` 依赖 `llm` 和 `tools`，所以严格说 `core` 不是"无依赖地基"——它是
"agent 的内核"，把执行层（llm / tools / storage）当适配器来用。真正的零依赖只有
`types` / `textutil` 两个。
"""

from __future__ import annotations

from .agent import Agent, StepLimitError
from .context import (
    DEFAULT_BUDGET_TOKENS,
    DEFAULT_KEEP_RECENT,
    DEFAULT_TOOL_KEEP_CHARS,
    CompactionResult,
    compact,
    estimate_messages,
    estimate_tokens,
)
from .events import (
    AssistantReplied,
    Event,
    EventHandler,
    StepStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from .textutil import flatten_and_clip, strip_unencodable
from .types import (
    AgentResult,
    Completion,
    ContentBlock,
    Message,
    Role,
    StopReason,
    TextBlock,
    ToolCallBlock,
    ToolDefinition,
    ToolResultBlock,
    Usage,
    pair_span,
)

__all__ = [
    "Agent",
    "AgentResult",
    "AssistantReplied",
    "Completion",
    "ContentBlock",
    "DEFAULT_BUDGET_TOKENS",
    "DEFAULT_KEEP_RECENT",
    "DEFAULT_TOOL_KEEP_CHARS",
    "Event",
    "EventHandler",
    "CompactionResult",
    "Message",
    "pair_span",
    "Role",
    "StepLimitError",
    "StepStarted",
    "StopReason",
    "TextBlock",
    "ToolCallBlock",
    "ToolCallFinished",
    "ToolCallStarted",
    "ToolDefinition",
    "ToolResultBlock",
    "Usage",
    "compact",
    "estimate_messages",
    "estimate_tokens",
    "flatten_and_clip",
    "strip_unencodable",
]
