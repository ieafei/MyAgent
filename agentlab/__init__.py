"""agentlab：从零实现一个生产级 agent。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core.agent import Agent, StepLimitError
    from .core.types import AgentResult

__version__ = "0.1.0"

__all__ = ["Agent", "AgentResult", "StepLimitError", "__version__"]


def __getattr__(name: str) -> object:
    """保留顶层导入，同时允许单独使用基础契约。"""
    if name in {"Agent", "AgentResult", "StepLimitError"}:
        from . import core

        return getattr(core, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
