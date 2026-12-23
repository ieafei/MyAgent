"""文件 6：内置文件工具。

五个工具，共用同一套规矩：

    read_file    按行分页读
    write_file   整文件写（新建/覆盖）
    edit_file    精确替换，且必须唯一命中
    list_files   看目录结构
    grep         按正则找

它们共享一个前提：**工作区**。任何路径 `resolve()` 之后必须仍在根目录内，
越界直接抛 `ToolError`。这条检查只写一处（`_Workspace.resolve`）——
每个工具各写一份，迟早会漏一个，而漏掉的那个就是 shell。

**这里没有权限判断，是刻意的。** 越界检查是功能约束（工具必须能回答"这个路径
是不是在工作区里"），不等于"该不该让模型读"。谁能读、谁能写，取决于部署形态：
CLI 里用户就在键盘前，`.env` 该不该读由他自己决定；服务端多会话才需要硬隔离。
上一版把黑名单折进 `_Workspace`，结果是"一个路径匹配函数被摆成了 agent 的策略中枢"——
现在撤掉，等 CLI 的审批回路（`await approve(...)`）落地后一起重新设计。

这个文件独有的两个义务（纯逻辑模块没有这两个约束）：

1. **阻塞 IO 丢进 `asyncio.to_thread`。** registry 会用 gather 并发调工具，
   直接在事件循环里 `read_bytes()` 会让并发退化成串行。
2. **结果自带分页。** read_file 有 offset/limit，grep 有 max_matches。
   目标是日常使用中碰不到 registry 的截断闸门——截断只是最后一道保险。
"""

from __future__ import annotations

import asyncio
import os
import re
import stat
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path

from agentlab.tools.base import Tool, ToolError, ToolResult
from agentlab.tools.workspace import IGNORE_DIRS, Workspace

MAX_FILE_BYTES = 2_000_000
"""单个文本文件上限（约 2 MB）。超过就请模型换策略：先 grep，再 offset/limit 局部读。"""

MAX_READ_LINES = 2000
MAX_LIST_ENTRIES = 200
MAX_GREP_MATCHES = 50
"""三个上限分别管：一次读的行数、列目录条目、grep 命中数。

有上限的结果必须告诉模型"被截断了、下一步怎么缩小"，否则它会把"只看到 50 条"
当成"只有 50 条"。
"""


def _get_string_argument(
    tool_arguments: Mapping[str, object], key: str, default: str | None = None
) -> str:
    """取字符串参数。

    参数进来前 registry 已按 JSON Schema 校验过，所以这里的分支正常永不触发；
    留着是因为 Tool.run 也可能被直接调用（测试），且显式收窄类型能省掉 cast。
    """
    value = tool_arguments.get(key, default)
    if not isinstance(value, str):
        raise ToolError(f"参数 {key} 缺失或不是字符串")
    return value


def _get_integer_argument(tool_arguments: Mapping[str, object], key: str, default: int) -> int:
    value = tool_arguments.get(key, default)
    # bool 是 int 的子类，True 会被当成 1；显式排掉，免得 offset=True 静默生效。
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"参数 {key} 缺失或不是整数")
    return value


def _read_text(path: Path, workspace: Workspace) -> str:
    """阻塞读：存在性 / 目录 / 大小 / 二进制 / 编码，五道检查后再解码。"""
    display_path = workspace.get_display_path(path)
    if not path.exists():
        raise ToolError(f"文件不存在：{display_path}")
    if path.is_dir():
        raise ToolError(f"{display_path} 是目录；看目录内容请用 list_files")
    data = path.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise ToolError(
            f"{display_path} 太大（{len(data):,} 字节，上限 {MAX_FILE_BYTES:,}）。"
            "先用 grep 定位，再用 read_file 的 offset/limit 局部读。"
        )
    if b"\x00" in data[:4096]:
        raise ToolError(
            f"{display_path} 看起来是二进制文件（前 4KB 含 NUL 字节）；read_file 只读文本"
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as caught_error:
        raise ToolError(
            f"{display_path} 不是 UTF-8 文本（第 {caught_error.start} 字节解码失败）。"
            "如果它是 GBK 之类的编码，需要先转换。"
        ) from None


def _get_file_metadata(path: Path) -> os.stat_result | None:
    """写入前只接受普通文件，避免把目录或特殊文件整个替换掉。"""
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        raise ToolError(f"{path.name} 不是普通文件，不能覆盖")
    # 替换目录项只需要目录写权限，必须另外尊重原文件本身的写权限。
    if not os.access(path, os.W_OK):
        raise ToolError(f"{path.name} 没有写入权限")
    return metadata


async def _write_text(path: Path, content: str, original_file_stat: os.stat_result | None) -> None:
    """先写同一文件系统的临时副本，确认目标未变化后再一次替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".agentlab-write-") as directory:
        staged_path = Path(directory) / "content"
        # 线程只写副本。取消等待后即使线程仍在跑，也不会执行下面的替换步骤。
        await asyncio.to_thread(staged_path.write_text, content, encoding="utf-8")
        if original_file_stat is None:
            # 新文件排他发布，避免竞态中覆盖另一个进程刚创建的文件。
            try:
                os.link(staged_path, path)
            except FileExistsError:
                raise ToolError("目标文件已被创建，请重新读取后再修改") from None
            return
        staged_path.chmod(original_file_stat.st_mode & 0o777)
        current_file_stat = _get_file_metadata(path)
        if (
            current_file_stat is None
            or not os.path.samestat(original_file_stat, current_file_stat)
            or original_file_stat.st_size != current_file_stat.st_size
            or original_file_stat.st_mtime_ns != current_file_stat.st_mtime_ns
            or original_file_stat.st_ctime_ns != current_file_stat.st_ctime_ns
        ):
            raise ToolError("目标文件已被修改或删除，请重新读取后再修改")
        staged_path.replace(path)


class _WorkspaceTool(Tool):
    """持有工作区的工具基类：子类只管自己的参数和行为。"""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace


class ReadFile(_WorkspaceTool):
    name = "read_file"
    can_run_in_parallel = True
    description = (
        "读取工作区内的文本文件，按行分页。修改文件之前先用它看清原文："
        "结果头部会标出读到的行号范围与全文行数，超大文件用 offset/limit 分段读。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的路径，如 agentlab/types.py"},
            "offset": {
                "type": "integer",
                "minimum": 1,
                "description": "从第几行开始读（1 表示文件开头）",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 5000,
                "description": "最多读多少行，默认 2000",
            },
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        path = self._workspace.resolve_path(_get_string_argument(tool_arguments, "path"))
        offset = _get_integer_argument(tool_arguments, "offset", 1)
        limit = _get_integer_argument(tool_arguments, "limit", MAX_READ_LINES)

        text = await asyncio.to_thread(_read_text, path, self._workspace)
        lines = text.splitlines()
        total_lines = len(lines)
        display_path = self._workspace.get_display_path(path)

        if total_lines == 0:
            return ToolResult.success(f"{display_path} 是空文件（0 字节）")
        if offset > total_lines:
            raise ToolError(
                f"{display_path} 只有 {total_lines} 行，offset={offset} 超出末尾；"
                f"要看结尾请用 offset={max(1, total_lines - limit + 1)}"
            )

        requested_lines = lines[offset - 1 : offset - 1 + limit]
        last_line_number = offset - 1 + len(requested_lines)

        # 头部是分页的路标：没有它，模型不知道自己在哪一段，也不知道还有没有下文。
        header = f"{display_path}  第 {offset}–{last_line_number} 行 / 共 {total_lines} 行"
        pagination_hints: list[str] = []
        if offset > 1:
            pagination_hints.append(f"前面还有 {offset - 1} 行")
        if last_line_number < total_lines:
            pagination_hints.append(f"用 offset={last_line_number + 1} 继续")
        if pagination_hints:
            header += "（" + "；".join(pagination_hints) + "）"
        return ToolResult.success(header + "\n" + "\n".join(requested_lines))


class WriteFile(_WorkspaceTool):
    name = "write_file"
    description = (
        "新建或整体覆盖一个文本文件，父目录不存在会自动创建。"
        "只改文件里的一小段请用 edit_file——整文件重写容易把没读到的内容冲掉。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的路径"},
            "content": {"type": "string", "description": "文件的完整新内容（不是追加）"},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        path = self._workspace.resolve_path(_get_string_argument(tool_arguments, "path"))
        content = _get_string_argument(tool_arguments, "content")
        display_path = self._workspace.get_display_path(path)

        original_file_stat = _get_file_metadata(path)
        await _write_text(path, content, original_file_stat)

        action = "已覆盖" if original_file_stat else "已新建"
        detail = f"，原来 {original_file_stat.st_size:,} 字节" if original_file_stat else ""
        return ToolResult.success(
            f"{action} {display_path}（{len(content.splitlines())} 行，"
            f"{len(content)} 字符{detail}）"
        )


class EditFile(_WorkspaceTool):
    name = "edit_file"
    description = (
        "把文件里的 old_text 精确替换成 new_text，old_text 必须在文件里唯一出现。"
        "必须与原文逐字符一致（含缩进与空行）；找不到或匹配多处都会失败并说明原因。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的路径"},
            "old_text": {"type": "string", "description": "要被替换的原文，必须唯一命中"},
            "new_text": {"type": "string", "description": "替换成什么；允许空字符串（即删除）"},
        },
        "required": ["path", "old_text", "new_text"],
        "additionalProperties": False,
    }

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        path = self._workspace.resolve_path(_get_string_argument(tool_arguments, "path"))
        old_text = _get_string_argument(tool_arguments, "old_text")
        new_text = _get_string_argument(tool_arguments, "new_text")
        display_path = self._workspace.get_display_path(path)

        if not old_text:
            raise ToolError("old_text 不能为空；要整体替换请用 write_file")
        if old_text == new_text:
            raise ToolError("old_text 与 new_text 完全一样，这次调用不会产生任何改动")

        original_file_stat = _get_file_metadata(path)
        if original_file_stat is None:
            raise ToolError(f"文件不存在：{display_path}")
        text = await asyncio.to_thread(_read_text, path, self._workspace)
        match_count = text.count(old_text)
        if match_count == 0:
            raise ToolError(
                f"在 {display_path} 里没找到 old_text。请先用 read_file 确认原文："
                "缩进、空行、行尾空格、引号必须完全一致。"
            )
        if match_count > 1:
            raise ToolError(
                f"old_text 在 {display_path} 里出现了 {match_count} 次，无法确定改哪一处。"
                "请把它扩大到能唯一定位，例如带上相邻的一两行。"
            )

        line_number = text[: text.index(old_text)].count("\n") + 1
        updated_text = text.replace(old_text, new_text, 1)
        await _write_text(path, updated_text, original_file_stat)
        return ToolResult.success(
            f"已修改 {display_path}（从第 {line_number} 行起替换 1 处；"
            f"文件现在 {len(updated_text.splitlines())} 行）"
        )


class ListFiles(_WorkspaceTool):
    name = "list_files"
    can_run_in_parallel = True
    description = (
        "列出工作区内某个目录的文件与子目录（跳过 .git/.venv 等），"
        "用来先看清项目结构再决定读哪个文件。目录名以 / 结尾。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的目录，默认 ."},
            "depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": 4,
                "description": "展开几层，默认 2",
            },
        },
        "required": [],
        "additionalProperties": False,
    }

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        base = self._workspace.resolve_path(_get_string_argument(tool_arguments, "path", "."))
        depth = _get_integer_argument(tool_arguments, "depth", 2)
        display_path = self._workspace.get_display_path(base)

        if base.is_file():
            raise ToolError(f"{display_path} 是文件；看单个文件请用 read_file")
        if not base.exists():
            raise ToolError(f"目录不存在：{display_path}")

        entries, reached_entry_limit = await asyncio.to_thread(
            self._list_directory_entries, base, depth
        )
        if not entries:
            return ToolResult.success(f"{display_path} 是空目录（已跳过 .git/.venv 等）")

        summary = f"共 {len(entries)} 项"
        if reached_entry_limit:
            summary += f"（已到上限 {MAX_LIST_ENTRIES}，用更具体的 path 缩小）"
        return ToolResult.success("\n".join(entries) + "\n" + summary)

    def _list_directory_entries(self, base: Path, depth: int) -> tuple[list[str], bool]:
        """深度优先、最多 depth 层。返回 (条目, 是否被上限截断)。

        必须是深度优先：`src/` 的下一行就该是 `src/app.py`，
        而不是把所有浅层文件列完、再回头补子目录内容——那样的输出读起来像乱序。
        """
        entries: list[str] = []

        def collect_directory_entries(directory: Path, level: int) -> bool:
            """递归一层；返回 True 表示触到条目上限，需要一路往回收。"""
            # 目录在前、同类按名字排：输出稳定，模型才能对比两次列目录的差异。
            try:
                children = sorted(
                    directory.iterdir(), key=lambda entry: (entry.is_file(), entry.name.lower())
                )
            except PermissionError:
                # 别人的私有目录（/tmp/systemd-private-*、~/.cache 里的 0700）
                # 不该让整条 list_files 失败：跳过一个目录，比列不出其余 99 个有用。
                return False
            for child in children:
                relative_path = child.relative_to(self._workspace.root).as_posix()
                if child.is_dir():
                    if child.name in IGNORE_DIRS:
                        continue
                    entries.append(relative_path + "/")
                    if level + 1 < depth and collect_directory_entries(child, level + 1):
                        return True
                else:
                    entries.append(relative_path)
                if len(entries) >= MAX_LIST_ENTRIES:
                    return True
            return False

        try:
            truncated = collect_directory_entries(base, 0)
        except OSError as caught_error:
            raise ToolError(
                f"读目录失败：{self._workspace.get_display_path(base)}（{caught_error.strerror}）"
            ) from None
        return entries, truncated


_MARKDOWN_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")


def _get_markdown_sections(file_lines: list[str]) -> Iterator[tuple[int, list[str]]]:
    """按相邻的 # 标题切块，返回起始行号和原文。首个标题前的文字单独成块。"""
    section_start_index = 0
    code_fence = ""
    for line_index, file_line in enumerate(file_lines):
        # 代码示例里的 Python 注释也可能以 "# " 开头。
        if code_fence:
            closing_fence_match = re.fullmatch(r" {0,3}(`+|~+)[ \t]*", file_line)
            if closing_fence_match and closing_fence_match.group(1).startswith(code_fence):
                code_fence = ""
            continue
        opening_fence_match = re.match(r" {0,3}(`{3,}|~{3,})", file_line)
        if opening_fence_match:
            code_fence = opening_fence_match.group(1)
        elif _MARKDOWN_HEADING.match(file_line):
            if line_index > section_start_index:
                yield section_start_index + 1, file_lines[section_start_index:line_index]
            section_start_index = line_index
    if section_start_index < len(file_lines):
        yield section_start_index + 1, file_lines[section_start_index:]


class Grep(_WorkspaceTool):
    name = "grep"
    can_run_in_parallel = True
    description = (
        "在工作区内逐行按正则搜索，默认返回 文件:行号: 内容。"
        "需要 Markdown 原文和出处时，用 result_unit=section 返回命中小节及行号范围。"
        "没有命中时不要立刻断言不存在：先确认 pattern 的转义和 glob 是否正确。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Python 正则，例如 def\\s+\\w+"},
            "path": {"type": "string", "description": "搜索起点（目录或文件），默认 ."},
            "glob": {"type": "string", "description": "文件名过滤，如 *.py"},
            "result_unit": {
                "type": "string",
                "enum": ["line", "section"],
                "description": "默认 line。section 只搜 .md，标题命中优先，同节只返回一次。",
            },
            "max_matches": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "description": "最多返回多少条命中，默认 50",
            },
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    async def run(self, tool_arguments: Mapping[str, object]) -> ToolResult:
        pattern = _get_string_argument(tool_arguments, "pattern")
        base = self._workspace.resolve_path(_get_string_argument(tool_arguments, "path", "."))
        glob = _get_string_argument(tool_arguments, "glob", "") or None
        return_sections = _get_string_argument(tool_arguments, "result_unit", "line") == "section"
        if return_sections and not glob:
            glob = "*.md"
        max_matches = _get_integer_argument(tool_arguments, "max_matches", MAX_GREP_MATCHES)

        try:
            regex = re.compile(pattern)
        except re.error as caught_error:
            raise ToolError(
                f"正则不合法：{caught_error}。要搜字面量里的特殊字符，请先转义（\\. \\[ \\]）。"
            ) from None
        if not base.exists():
            raise ToolError(f"路径不存在：{self._workspace.get_display_path(base)}")

        matches, scanned_file_count, reached_match_limit = await asyncio.to_thread(
            self._search_files, base, regex, glob, max_matches, return_sections
        )
        if not matches:
            file_filter = f"glob={glob!r}" if glob else "全部文本文件"
            return ToolResult.success(
                f"没有匹配：pattern={pattern!r}（{file_filter}，扫描 {scanned_file_count} 个文件）"
            )

        formatted_matches = "\n".join(matches)
        limit_notice = (
            f"（已到上限 {max_matches} 条，可能还有更多：加上 glob 或收紧 pattern）"
            if reached_match_limit
            else ""
        )
        # 两种模式都把工具提示放在原文之前，避免被当作最后一行的内容引用。
        if return_sections:
            header = f"grep 返回 {len(matches)} 个小节{limit_notice}，格式为 行号|原文"
        else:
            header = f"匹配 {len(matches)} 处{limit_notice}："
        return ToolResult.success(f"{header}\n{formatted_matches}")

    def _search_files(
        self,
        base: Path,
        regex: re.Pattern[str],
        glob: str | None,
        max_matches: int,
        return_sections: bool,
    ) -> tuple[list[str], int, bool]:
        """返回 (命中行或小节, 扫描文件数, 是否触顶)。二进制与超大文件直接跳过。"""
        matches: list[str] = []
        body_only_matches: list[str] = []
        scanned_file_count = 0
        for path in self._workspace.list_matching_files(base, glob):
            if return_sections and path.suffix != ".md":
                continue
            try:
                if path.is_symlink() and not path.resolve().is_relative_to(self._workspace.root):
                    continue
                scanned_file_count += 1
                file_bytes = path.read_bytes()
            except OSError:
                continue
            if len(file_bytes) > MAX_FILE_BYTES or b"\x00" in file_bytes[:4096]:
                continue
            try:
                text = file_bytes.decode("utf-8")
            except UnicodeDecodeError:
                continue
            display_path = self._workspace.get_display_path(path)
            file_lines = text.splitlines()
            if not return_sections:
                for line_number, file_line in enumerate(file_lines, 1):
                    if regex.search(file_line):
                        matches.append(f"{display_path}:{line_number}: {file_line.strip()[:200]}")
                        if len(matches) >= max_matches:
                            return matches, scanned_file_count, True
                continue

            for first_line_number, section_lines in _get_markdown_sections(file_lines):
                # 正文先命中也要继续找标题，后面的文件里可能有更相关的小节。
                if _MARKDOWN_HEADING.match(section_lines[0]) and regex.search(section_lines[0]):
                    target_matches = matches
                elif len(body_only_matches) < max_matches and any(
                    regex.search(file_line) for file_line in section_lines
                ):
                    target_matches = body_only_matches
                else:
                    continue
                last_line_number = first_line_number + len(section_lines) - 1
                # 匹配结束后再加原文件行号，空行也占一行，方便模型逐句引用。
                numbered_section = "\n".join(
                    f"{line_number}|{file_line}"
                    for line_number, file_line in enumerate(section_lines, start=first_line_number)
                )
                target_matches.append(
                    f"{display_path}:{first_line_number}-{last_line_number}:\n{numbered_section}"
                )
                if len(matches) >= max_matches:
                    return matches, scanned_file_count, True

        matches.extend(body_only_matches[: max_matches - len(matches)])
        return matches, scanned_file_count, len(matches) >= max_matches


def make_file_tools(root: str | Path = ".") -> list[Tool]:
    """建一整套文件工具，共用同一个工作区根。

    返回 list[Tool] 而不是五个独立变量：调用方拿到就统一往 registry 里注册，
    不用记"这批工具有哪几个"。
    """
    workspace = Workspace(root)
    return [
        ReadFile(workspace),
        WriteFile(workspace),
        EditFile(workspace),
        ListFiles(workspace),
        Grep(workspace),
    ]


__all__ = [
    "IGNORE_DIRS",
    "EditFile",
    "Grep",
    "ListFiles",
    "ReadFile",
    "WriteFile",
    "make_file_tools",
]
