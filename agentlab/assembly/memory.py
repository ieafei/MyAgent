"""每轮任务开始时，将磁盘上的最新记忆格式化为提示词段落。"""

from ..storage.memory_store import MEMORY_FILE_PATH_DISPLAY, load_memory


def build_memory_section() -> str:
    """空记忆也保留使用说明，让模型知道如何保存第一条。"""
    content = load_memory()
    lines = [
        "## 跨会话记忆（memory）",
        "",
        "以下是你过去积累的记忆（用户偏好、经验教训），跨会话、跨项目生效。",
        "对话中了解到值得长期记住的事，用 save_memory 工具更新（合并已有条目、保持紧凑）。",
        "",
    ]
    if content:
        lines.append(content)
    else:
        lines.append(f"当前没有已存记忆（文件 {MEMORY_FILE_PATH_DISPLAY} 还不存在或为空）。")
    return "\n".join(lines)
