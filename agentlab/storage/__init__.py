"""存储层：会话、运行用量、输出存档的落盘。

三个 store 各自管一种文件，共享同一个约定：只追加、坏行跳过、环境变量可覆盖路径。
数据类（`Session` / `AgentRunRecord` / `AgentRunSummary`）随 store 一起放在这里——它们只描述
"这一层存的是什么"，不依赖执行层，所以和 store 住同一层而不是散在顶层。
"""

from __future__ import annotations

from .run_usage import DEFAULT_PATH, AgentRunUsage, AgentRunRecord, AgentRunSummary
from .session import DEFAULT_DIR, DEFAULT_MAX_MESSAGES, Session, SessionStore
from .output_archive import OUTPUT_ARCHIVE_DIRNAME, OutputArchive

__all__ = [
    "DEFAULT_DIR",
    "DEFAULT_MAX_MESSAGES",
    "DEFAULT_PATH",
    "OUTPUT_ARCHIVE_DIRNAME",
    "AgentRunUsage",
    "AgentRunRecord",
    "AgentRunSummary",
    "Session",
    "SessionStore",
    "OutputArchive",
]
