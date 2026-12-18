"""模型适配层：把各家厂商的协议翻译成 agentlab.core.types 里的统一形状。"""

from typing import TYPE_CHECKING

from agentlab.llm.base import (
    AuthError,
    BadRequestError,
    LLMClient,
    LLMError,
    NetworkError,
    RateLimitError,
    ResponseFormatError,
    ServerError,
)

if TYPE_CHECKING:
    from agentlab.llm.openai_compat import (
        DEFAULT_BASE_URL,
        DEFAULT_MODEL,
        OpenAIClient,
    )


def __getattr__(name: str) -> object:
    """单独导入 LLMClient 时无需加载 HTTP 适配器。"""
    # base 的接口已在模块顶层绑定，剩下的公开名称都来自适配器。
    if name in __all__:
        from . import openai_compat

        return getattr(openai_compat, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "AuthError",
    "BadRequestError",
    "LLMClient",
    "LLMError",
    "NetworkError",
    "OpenAIClient",
    "RateLimitError",
    "ResponseFormatError",
    "ServerError",
]
