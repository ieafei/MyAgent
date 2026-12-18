"""跨会话记忆的文件位置、完整读写和容量约束。"""

from pathlib import Path

MEMORY_FILE_PATH_DISPLAY = "~/.agentlab/memories/MEMORY.md"
MEMORY_FILE = Path(MEMORY_FILE_PATH_DISPLAY).expanduser()
MEMORY_MAX_CHARS = 8_000


def load_memory() -> str:
    """读取全部已有记忆，避免覆盖保存时丢失未展示的尾部。"""
    if not MEMORY_FILE.is_file():
        return ""
    return MEMORY_FILE.read_text(encoding="utf-8", errors="replace").strip()


def save_memory(content: str) -> int:
    """保存合并后的记忆全文，返回去除首尾空白后的字符数。"""
    content = content.strip()
    if not content:
        raise ValueError("记忆内容为空：要么写有内容的记忆，要么别调这个工具。")
    if len(content) > MEMORY_MAX_CHARS:
        raise ValueError(
            f"记忆太长（{len(content)} 字符，上限 {MEMORY_MAX_CHARS}）。"
            "合并或精简条目后重写：优先更新已有条目，删掉不再重要的细节。"
        )
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_FILE.write_text(content + "\n", encoding="utf-8")
    return len(content)
