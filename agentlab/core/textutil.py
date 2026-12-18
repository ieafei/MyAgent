"""文本处理的两个工具：编码安全 + 展示截断。

原来散在两个文件：`encodable.py`（`strip_unencodable`）和 `textutil.py`
（`clip_whitespace`）。两者都是「把一段可能很脏的文本变干净」，且各只有一个函数，
合并成一个文件。两个函数各管一端：

- `strip_unencodable`：删掉编不进 UTF-8 的代理区字符，保证一定编得出去；
- `flatten_and_clip`：压平空白再按长度截断，供日志与终端展示用。
"""

from __future__ import annotations


def strip_unencodable(text: str) -> str:
    """删掉编不进 UTF-8 的字符，保证一定编得出去。

    合法 emoji（U+1F600 之类）不在代理区，原样保留；只有代理区里的码位会被删。

    先扫一遍再决定要不要重建字符串：绝大多数文本不含这类字符，此时直接返回同一个
    对象，不做全量复制——这个函数会在每条消息、每一轮请求上跑。
    """
    if not any(0xD800 <= ord(character) < 0xE000 for character in text):
        return text
    return "".join(character for character in text if not 0xD800 <= ord(character) < 0xE000)


def flatten_and_clip(text: str, limit: int) -> str:
    """压平空白再截断：多行文本压平后一行放得下，超长就截断并补 `…`。"""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


__all__ = ["flatten_and_clip", "strip_unencodable"]
