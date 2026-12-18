"""核心契约、事件与上下文。访问主循环时才加载模型和工具依赖。"""

from typing import TYPE_CHECKING

from .context import (
    DEFAULT_BUDGET_TOKENS,
    DEFAULT_KEEP_RECENT,
    DEFAULT_TOOL_KEEP_CHARS,
    CompactionResult,
    compact_messages,
    estimate_message_tokens,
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
    get_message_group_size,
)

if TYPE_CHECKING:
    from .agent import Agent, StepLimitError


def __getattr__(name: str) -> object:
    if name in {"Agent", "StepLimitError"}:
        from . import agent

        return getattr(agent, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
    "get_message_group_size",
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
    "compact_messages",
    "estimate_message_tokens",
    "estimate_tokens",
    "flatten_and_clip",
    "strip_unencodable",
]
