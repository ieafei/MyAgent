"""JSONL 落盘的两个公共动作：追加、逐行读。

`session.py` 和 `run_usage.py` 各自把领域对象变成一行 dict（`_message_to_record` /
`_record_to_json_line`），这里只管"dict 怎么进出文件"的机械部分：建目录、编码、
每行一条、逐行读回。领域转换留在各自文件里，不混进来——那个该各自负责，
这个该共用。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path


def append_lines(path: Path, records: Iterable[object]) -> None:
    """把一批 dict 追加成 JSONL 行（每行一条）。目录不存在就建。

    `ensure_ascii=False`：正文里可能有中文，写盘不转义，`tail -1` 才读得顺。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file_handle:
        for record in records:
            file_handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def iter_lines(path: Path) -> Iterator[str]:
    """逐行读回非空行（每行已 strip）。文件不存在时一个都不 yield。

    只做到"读出行"为止：`json.loads` 和坏行处理是调用方的事——两个调用方对
    坏行的口径不同（一个记数、一个按缺字段 / 类型错分开提示），不该硬并。
    `errors="replace"`：文件被外力改坏成非 UTF-8 时，读回替换而不是整体抛错。
    """
    if not path.exists():
        return
    with path.open(encoding="utf-8", errors="replace") as file_handle:
        for json_line in file_handle:
            trimmed_line = json_line.strip()
            if trimmed_line:
                yield trimmed_line


__all__ = ["append_lines", "iter_lines"]
