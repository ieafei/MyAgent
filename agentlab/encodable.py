"""让字符串一定能在 UTF-8 里存活。

Python 的 str 允许存一种"看起来正常、却写不出去"的字符：代理区（`\\ud800`–`\\udfff`）
里的码位。它们有两个来源——

- emoji 的 UTF-16 代理对被切开一半，或者模型吐出了不成对的 `\\u` 转义；
- 终端用 surrogateescape 解码（PEP 383），把读不懂的坏字节换成了这个区间的字符。

两者都能进内存、能 print、能写日志，只在真正编码成字节的那一刻抛
`UnicodeEncodeError: surrogates not allowed`——而那时堆栈已经在 httpx 里面，
完全看不出是历史消息里的哪一条坏了。

这里只做一件事：把它们删掉，不换成 `�`。半个 emoji 是残片不是内容，留个占位符
反而让正文看起来像程序出了 bug。
"""

from __future__ import annotations


def strip_unencodable(text: str) -> str:
    """删掉编不进 UTF-8 的字符，保证一定编得出去。

    合法 emoji（U+1F600 之类）不在代理区，原样保留；只有代理区里的码位会被删。

    先扫一遍再决定要不要重建字符串：绝大多数文本不含这类字符，此时直接返回同一个
    对象，不做全量复制——这个函数会在每条消息、每一轮请求上跑。
    """
    if not any(0xD800 <= ord(ch) < 0xE000 for ch in text):
        return text
    return "".join(ch for ch in text if not 0xD800 <= ord(ch) < 0xE000)


__all__ = ["strip_unencodable"]
