"""文件 8：会话（消息历史 + JSONL 落盘）。

解决的问题：一句话跑完，进程还在，下一句要接得上上一句；**进程退出后也要接得上**（`--resume`）。

同一台 Linux 主机上的多个终端共用会话目录。写操作持短时目录锁，不跨模型请求持锁。
不负责上下文压缩和加密。

两样东西：

- `Session` —— 纯数据：一个 id 加一串消息，加两个原地操作（追加、裁剪）。**不碰磁盘。**
- `SessionStore` —— 它们住哪儿：一个会话一个 `.jsonl` 文件，一条消息一行，只追加。
  会话只有两态：活动（`{id}.jsonl`）和归档（`archived/{id}.jsonl`），delete_session /
  archive_session / unarchive_session 只是在这两态之间移动或删掉文件，语义对齐 codex 的
  `codex delete / archive / unarchive`（archive 只对活动会话生效、unarchive 只对归档
  生效、delete 两态都能删）。

存储格式（4.14 R4：按事件存，不按消息列表存）::

    {"type":"message","ts":1764556800.12,
     "message":{"role":"user","blocks":[{"type":"text","text":"读一下 README"}]}}

原始消息始终追加。采用摘要时再写一行 `compaction`，完整记录新的活动历史。
续聊使用最后一次有效压缩及其后的消息。原始轨迹只读取 `message` 行。

三条踩过的坑，写死在实现里：

1. **不写 OpenAI 的 wire shape。** 协议里 `role="tool"` 没有 `is_error` 字段，照抄
   就会丢"这个工具失败过"——`ToolResultBlock.is_error` 存在的理由就是它。所以按
   `{"role", "blocks": [...]}` 自己存，转换只在本文件里。
2. **坏行跳过，不整体失败。** 进程被 kill 时最后一行大概率是半截 JSON，这是常态
   而不是异常；读回时接住 `JSONDecodeError` 记一条 warning 继续。
3. **id 会变成文件名，所以先过白名单。** `--resume ../../etc/passwd` 不能拼出工作区
   外的路径。
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..core.textutil import strip_unencodable
from ..core.types import (
    Message,
    Role,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    get_message_group_size,
)
from .jsonl import append_lines, iter_lines

log = logging.getLogger(__name__)

DEFAULT_DIR = Path.home() / ".agentlab" / "sessions"
"""默认落盘目录。环境变量 `AGENTLAB_SESSIONS` 优先于它（验证脚本与测试用）。"""

DIR_ENV = "AGENTLAB_SESSIONS"

ARCHIVED_DIR = "archived"
"""归档会话所在的子目录名。目录结构只有一层区分：活动文件直接躺在会话根目录下
（`~/.agentlab/sessions/20261210-010101.jsonl`），归档的移到根目录下的 `archived/`
子目录里（`~/.agentlab/sessions/archived/20261210-010101.jsonl`）。根目录就是
`SessionStore.directory`，不是子目录。

用子目录而不是改后缀：`ids()` 的 glob 天然只扫活动区（不递归），归档会话自动从
「--resume 接最近」和「:sessions 列表」里消失，不需要任何过滤代码。目录移动还能
保留 mtime，`-l` 里显示的「最近更新」时间不丢。
"""

DEFAULT_MAX_MESSAGES = 60
"""单个会话读回时最多留多少条消息。条数不是 token 的精确代理，但能把上下文关在笼子里。"""

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
"""会话 id 白名单：字母或数字开头，其后只允许字母、数字、`.`、`_`、`-`，最长 64。

开头限制成字母数字，`..` 和 `.hidden` 就都进不来了；不用再单独判 `..`。
"""

_ROLES = frozenset({"system", "user", "assistant", "tool"})


def _get_file_version(path: Path) -> tuple[int, int, int, int]:
    """文件身份和内容版本。旧终端不能向已被替换或改写的历史追加。"""
    metadata = path.stat()
    return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns


@dataclass(slots=True)
class Session:
    """一个会话的活动消息，直接供下一轮推理使用。

    怎么持久化归 `SessionStore`，串行归调度方（CLI 单进程串行）。这里只有数据和两个
    原地操作，所以构造一个 `Session` 不需要磁盘、不需要事件循环，测试里能直接造。
    """

    id: str
    messages: list[Message] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    preview: str = ""
    """文件里第一条有文本的 user 消息，压平成一行；`-l` 列表的标题。

    读回时顺手从文件头收集（`_read_session`），不单独落盘——消息本身就在文件里，存两份
    必然漂移。新开的会话没有它（空串）；`trim_messages()` 裁历史不影响（收集发生在裁剪前）。
    """
    file_version: tuple[int, int, int, int] | None = field(default=None, repr=False, compare=False)
    """仅在内存中用于保存前核对；None 表示从未落盘的新会话。"""

    def append_messages(self, *messages: Message) -> None:
        """未产生新摘要时，向活动历史追加本轮消息。"""
        self.messages.extend(messages)
        self.updated_at = time.time()

    def trim_messages(self, limit: int) -> int:
        """裁到 `limit` 条以内，返回丢掉的条数。

        两条规则：

        1. 保留开头的 system 和最近的交接摘要；
        2. 丢 `assistant(tool_calls)` 时，把它后面连续的 `tool` 消息一起丢——留一半
           就是非法历史，下一次请求直接 400。这条配对规则在 `get_message_group_size`（types.py）。
        """
        protected_prefix_size = 1 if self.messages and self.messages[0].role == "system" else 0
        latest_summary = next(
            (message for message in reversed(self.messages) if message.is_summary), None
        )
        dropped_message_count = 0
        while len(self.messages) > limit and len(self.messages) > protected_prefix_size:
            if self.messages[protected_prefix_size] is latest_summary:
                protected_prefix_size += 1
                continue
            group_size = get_message_group_size(self.messages, protected_prefix_size)
            del self.messages[protected_prefix_size : protected_prefix_size + group_size]
            dropped_message_count += group_size
        return dropped_message_count


# ---------------------------------------------------------------------------
# 转换：Message ⇄ message_record
#
# session_record 对应一整行 JSON。普通行包含一个消息字典 message_record，
# 快照行包含一组消息字典 compacted_messages，每个字典都能还原为一条 Message。
#
# 放在这里而不是 types.py：契约文件不写序列化（working-agreement 3）。
# ---------------------------------------------------------------------------


def _block_to_record(block: TextBlock | ToolCallBlock | ToolResultBlock) -> dict[str, object]:
    """一个内容块 → 它在文件里的样子。`text` / `arguments` / `content` 都先过一遍清洗。"""
    if isinstance(block, TextBlock):
        return {"type": "text", "text": strip_unencodable(block.text)}
    if isinstance(block, ToolCallBlock):
        return {
            "type": "tool_call",
            "id": block.id,
            "name": block.name,
            "arguments": strip_unencodable(block.arguments),
        }
    return {
        "type": "tool_result",
        "tool_call_id": block.tool_call_id,
        "content": strip_unencodable(block.content),
        "is_error": block.is_error,
    }


def _message_to_record(message: Message) -> dict[str, object]:
    """一条消息 → 它在文件里的样子（`blocks` 里是内容块的 record）。"""
    message_record: dict[str, object] = {
        "role": message.role,
        "blocks": [_block_to_record(block) for block in message.content],
    }
    if message.is_summary:
        message_record["is_summary"] = True
    return message_record


def _record_to_block(block_record: object) -> TextBlock | ToolCallBlock | ToolResultBlock | None:
    """一块 record → 一个内容块；不认识的类型返回 None（跳过这一块，保留同条消息的其余块）。"""
    if not isinstance(block_record, dict):
        raise ValueError(f"内容块不是对象：{block_record!r}")
    block_type = block_record.get("type")
    if block_type == "text":
        return TextBlock(text=strip_unencodable(str(block_record["text"])))
    if block_type == "tool_call":
        return ToolCallBlock(
            id=str(block_record["id"]),
            name=str(block_record["name"]),
            arguments=strip_unencodable(str(block_record["arguments"])),
        )
    if block_type == "tool_result":
        return ToolResultBlock(
            tool_call_id=str(block_record["tool_call_id"]),
            content=strip_unencodable(str(block_record["content"])),
            is_error=bool(block_record.get("is_error", False)),
        )
    log.warning("[session] 跳过未知内容块类型 %r（新版本写的？）", block_type)
    return None


def _record_to_message(message_record: object) -> Message:
    """一条 record → 一条消息。字段缺失让它抛 KeyError，由调用方按"坏行"处理。"""
    if not isinstance(message_record, dict):
        raise ValueError(f"消息不是对象：{message_record!r}")
    role = message_record["role"]
    if role not in _ROLES:
        raise ValueError(f"未知角色：{role!r}")
    blocks = [
        _record_to_block(block_record)
        for block_record in cast(list[object], message_record["blocks"])
    ]
    return Message(
        role=cast(Role, role),
        content=tuple(block for block in blocks if block is not None),
        is_summary=message_record.get("is_summary") is True,
    )


# ---------------------------------------------------------------------------
# 会话目录：一个会话一个文件
# ---------------------------------------------------------------------------


class SessionStore:
    """同一会话目录内，活动区和归档区共享一个 ID 空间。归档保留 ID，删除释放 ID。

    空会话不落文件：`open()` 只读，`save()` 才创建。否则 `--resume`（取最新）
    会翻到一堆一个字的空壳。
    """

    def __init__(
        self,
        directory: str | Path | None = None,
        *,
        max_messages: int = DEFAULT_MAX_MESSAGES,
    ) -> None:
        session_directory = directory or os.environ.get(DIR_ENV) or DEFAULT_DIR
        self.directory = Path(session_directory).expanduser()
        self._max_messages = max_messages

    def get_session_path(self, session_id: str) -> Path:
        """活动会话的文件路径。**先校验 id**：这个值会直接拼进文件名。"""
        if not _ID_RE.fullmatch(session_id):
            raise ValueError(
                f"非法会话 id：{session_id!r}"
                "（只允许字母、数字、'.' '_' '-'，须以字母或数字开头，最长 64）"
            )
        return self.directory / f"{session_id}.jsonl"

    def get_archived_session_path(self, session_id: str) -> Path:
        """归档会话的文件路径。校验和拼法都复用 `path()`，只换目录。"""
        return self.directory / ARCHIVED_DIR / self.get_session_path(session_id).name

    def is_id_in_use(self, session_id: str) -> bool:
        """自动选名和分叉时跳过任一区已用的 ID，包括旧版遗留的冲突。"""
        return (
            self.get_session_path(session_id).exists()
            or self.get_archived_session_path(session_id).exists()
        )

    def find_session_path(self, session_id: str) -> Path | None:
        """按 ID 找到唯一历史。旧数据有歧义时不替用户选择，写操作在锁内调用。"""
        active_path = self.get_session_path(session_id)
        archived_path = self.get_archived_session_path(session_id)
        if archived_path.exists():
            if active_path.exists():
                raise FileExistsError(
                    f"活动区和归档区都有会话 {session_id}，两份历史均已保留。"
                    f"可用 --fork {session_id} 复制活动历史"
                )
            return archived_path
        return active_path if active_path.exists() else None

    def _find_active_path(self, session_id: str) -> Path | None:
        """归档 ID 不能用于新建、续聊或追加。"""
        session_path = self.find_session_path(session_id)
        if session_path is not None and session_path.parent != self.directory:
            raise FileExistsError(f"会话 {session_id} 已归档，请先 --unarchive {session_id}")
        return session_path

    @contextmanager
    def _lock_directory(self) -> Iterator[None]:
        """用同一把目录锁串行化检查和写入。锁单个文件无法保护尚不存在的目标。"""
        self.directory.mkdir(parents=True, exist_ok=True)
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(directory_fd)

    def open_session(self, session_id: str, *, create_if_missing: bool = True) -> Session:
        """打开活动历史。只有两区都空闲且允许新建时，才返回尚未落盘的空会话。"""
        active_path = self._find_active_path(session_id)
        if active_path is not None:
            return self._read_session(active_path, session_id)
        if not create_if_missing:
            raise FileNotFoundError(
                f"没有会话 {session_id}，请用 -l 查看已有会话或用 --session {session_id} 新建"
            )
        return Session(id=session_id)

    def open_archived_session(self, session_id: str) -> Session:
        """只读指定的归档历史。归档区不能直接创建会话。"""
        return self._read_session(self.get_archived_session_path(session_id), session_id)

    def get_session_transcript(self, session_id: str) -> list[Message]:
        """查看未压缩的原始记录，不受续聊的消息条数限制。"""
        session_path = self.find_session_path(session_id)
        if session_path is None:
            raise FileNotFoundError(f"会话不存在：{session_id}")
        return self._read_session(
            session_path, session_id, read_all_original_messages=True
        ).messages

    def save_session(
        self,
        session: Session,
        *new_messages: Message,
        compacted_history: tuple[Message, ...] | None = None,
    ) -> None:
        """先追加本轮原始消息，有新摘要时再追加一份完整的活动历史快照。

        `new_messages` 只含这次新增的消息，避免重复写入旧对话。
        `compacted_history` 包含摘要和所有保留的消息，包括本轮最终回答。

        先写盘再更新内存。两个终端同时使用同一个 ID 时，拒绝把旧上下文写进新历史。
        """
        if not new_messages:
            return
        saved_at = time.time()
        session_records: list[dict[str, object]] = [
            {"type": "message", "ts": saved_at, "message": _message_to_record(message)}
            for message in new_messages
        ]
        # 同一个会话 ID，先追加原始消息，再发布新活动历史。末行损坏仍能回放原文。
        if compacted_history:
            session_records.append(
                {
                    "type": "compaction",
                    "ts": saved_at,
                    "messages": [_message_to_record(message) for message in compacted_history],
                }
            )
        with self._lock_directory():
            active_path = self._find_active_path(session.id)
            if session.file_version is None:
                if active_path is not None:
                    raise FileExistsError(f"会话 {session.id} 已被占用，请换用新的会话 ID")
                active_path = self.get_session_path(session.id)
            elif active_path is None or _get_file_version(active_path) != session.file_version:
                raise OSError(f"会话 {session.id} 已变更或删除，请重新打开会话")
            append_lines(active_path, session_records)
            session.file_version = _get_file_version(active_path)
        if compacted_history:
            session.messages = list(compacted_history)
            session.updated_at = saved_at
        else:
            session.append_messages(*new_messages)

    def get_active_session_ids(self) -> list[str]:
        """现有**活动**会话 id，最近更新的排前面。

        归档区不在里面：glob 不递归，`archived/` 子目录天然被排除——`--resume` 接的
        最近会话、`:sessions` 的主列表都只看活动区，和 codex 的 resume picker 一致。
        """
        return self._list_session_ids(self.directory)

    def get_archived_session_ids(self) -> list[str]:
        """按更新时间从新到旧列出归档会话 ID，供 -l 展示。"""
        return self._list_session_ids(self.directory / ARCHIVED_DIR)

    def _list_session_ids(self, directory: Path) -> list[str]:
        """扫一个目录里的 `*.jsonl`，按 mtime 从新到旧返回 stem（过白名单）。"""
        if not directory.exists():
            return []
        modified_at_by_session_id: dict[str, int] = {}
        for session_path in directory.glob("*.jsonl"):
            if not _ID_RE.fullmatch(session_path.stem):
                continue
            try:
                modified_at_by_session_id[session_path.stem] = session_path.stat().st_mtime_ns
            except FileNotFoundError:
                # 扫描期间被另一终端归档、恢复或删除。
                continue
        return sorted(
            modified_at_by_session_id, key=modified_at_by_session_id.__getitem__, reverse=True
        )

    def get_latest_session(self) -> Session | None:
        """最近更新的那个活动会话；一个都没有就返回 None。`--resume` 不带 id 时用。"""
        active_session_ids = self.get_active_session_ids()
        return (
            self.open_session(active_session_ids[0], create_if_missing=False)
            if active_session_ids
            else None
        )

    def delete_session(self, session_id: str) -> bool:
        """永久删掉一个会话文件，活动区和归档区都找；删掉了返回 True。

        **不确认**：存储层不做交互，要不要问人是 CLI 的事（对齐 codex：`codex delete`
        在 CLI 层确认，存储层只管删）。找不到返回 False，调用方负责把话说清楚。
        """
        with self._lock_directory():
            session_path = self.find_session_path(session_id)
            if session_path is None:
                return False
            session_path.unlink()
            return True

    def archive_session(self, session_id: str) -> bool:
        """只有唯一的活动历史可以归档，目标已占用时禁止覆盖。"""
        with self._lock_directory():
            active_path = self.get_session_path(session_id)
            if self.find_session_path(session_id) != active_path:
                return False
            archived_path = self.get_archived_session_path(session_id)
            archived_path.parent.mkdir(parents=True, exist_ok=True)
            active_path.rename(archived_path)
            return True

    def unarchive_session(self, session_id: str) -> bool:
        """归档和恢复使用同一条唯一性规则，避免 rename 覆盖原有历史。"""
        with self._lock_directory():
            archived_path = self.get_archived_session_path(session_id)
            if self.find_session_path(session_id) != archived_path:
                return False
            archived_path.rename(self.get_session_path(session_id))
            return True

    def fork_session(self, source_session_id: str, new_session_id: str) -> Session | None:
        """把活动历史复制到新 ID。源不存在返回 None，已归档则提示先恢复。

        对齐 codex 的 `codex fork <SESSION_ID>`：fork 源只有**活动**会话（归档的先
        `--unarchive`），fork 出的是个全新 id、历史完整复制的会话，之后两边各自追加
        互不影响。与 codex 的刻意差异：codex 的 fork 支持按 turn 裁剪（`last_turn_id` /
        `before_turn_id`），agentlab 不做——文件模型没有 turn 边界，要裁剪不如 fork
        完让 `trim_messages()` 处理。

        按字节复制，保留原始时间戳、坏行及未知类型。排他创建目标，复制失败时清理残片。
        """
        source_path = self.get_session_path(source_session_id)
        target_path = self.get_session_path(new_session_id)
        with self._lock_directory():
            # 显式 fork 只读活动文件，旧版两区同名时也能把活动历史复制到新 ID。
            if not source_path.exists():
                if self.get_archived_session_path(source_session_id).exists():
                    raise FileExistsError(
                        f"会话 {source_session_id} 已归档，请先 --unarchive {source_session_id}"
                    )
                return None
            if self.is_id_in_use(new_session_id):
                raise FileExistsError(f"会话 {new_session_id} 已被占用，无法复制到同名会话")
            with source_path.open("rb") as source_file:
                target_file = target_path.open("xb")
                try:
                    with target_file:
                        shutil.copyfileobj(source_file, target_file)
                except BaseException:
                    target_path.unlink(missing_ok=True)
                    raise
            return self._read_session(target_path, new_session_id)

    def _read_session(
        self, session_path: Path, session_id: str, *, read_all_original_messages: bool = False
    ) -> Session:
        """逐行恢复会话，遇到坏行记录警告并跳过。

        续聊时用最近一份有效快照及后续消息。查看原始记录时跳过快照和条数裁剪。
        """
        file_version = _get_file_version(session_path)
        loaded_messages: list[Message] = []
        message_timestamps: list[float] = []
        invalid_record_count = 0
        first_user_text = ""
        for json_line in iter_lines(session_path):
            try:
                session_record = cast(dict[str, object], json.loads(json_line))
                # 顶层形状和 ts 都在 try 内：一行坏数据只该跳这一行，
                # 不该打断整个 --resume（文件被外力改坏时的三种坏法见评审 v2 §4.2）。
                if not isinstance(session_record, dict):
                    raise ValueError(f"记录不是对象：{type(session_record).__name__}")
                record_type = session_record.get("type")
                if record_type == "compaction":
                    if read_all_original_messages:
                        continue
                    compacted_messages = session_record["messages"]
                    if not isinstance(compacted_messages, list) or not compacted_messages:
                        raise ValueError("压缩记录缺少活动消息")
                    compacted_history = [
                        _record_to_message(message_record) for message_record in compacted_messages
                    ]
                    if not any(message.is_summary for message in compacted_history):
                        raise ValueError("压缩记录缺少交接摘要")
                    # 快照已包含摘要和保留的对话，后续原始消息从这里继续追加。
                    loaded_messages = compacted_history
                    continue
                if record_type != "message":
                    raise ValueError(f"未知记录类型 {record_type!r}")
                message = _record_to_message(session_record["message"])
                message_timestamp = float(cast(float, session_record.get("ts") or 0.0))
            except (ValueError, KeyError, TypeError) as error:
                invalid_record_count += 1
                log.warning("[session] 跳过 %s 的坏行：%s", session_path.name, error)
                continue
            if not first_user_text and message.role == "user":
                user_text_parts = [
                    block.text for block in message.content if isinstance(block, TextBlock)
                ]
                if user_text_parts:
                    first_user_text = " ".join(user_text_parts)
            loaded_messages.append(message)
            message_timestamps.append(message_timestamp)

        session = Session(
            id=session_id,
            messages=loaded_messages,
            created_at=min(message_timestamps) if message_timestamps else time.time(),
            updated_at=max(message_timestamps) if message_timestamps else time.time(),
            preview=first_user_text,
            file_version=file_version,
        )
        trimmed_message_count = (
            0 if read_all_original_messages else session.trim_messages(self._max_messages)
        )
        if invalid_record_count or trimmed_message_count:
            log.info(
                "[session] %s 读回 %d 条（跳过坏行 %d，裁掉 %d）",
                session_id,
                len(session.messages),
                invalid_record_count,
                trimmed_message_count,
            )
        return session


__all__ = ["Session", "SessionStore", "DEFAULT_DIR", "DEFAULT_MAX_MESSAGES"]
