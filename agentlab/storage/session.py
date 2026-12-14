"""文件 8：会话（消息历史 + JSONL 落盘）。

解决的问题：一句话跑完，进程还在，下一句要接得上上一句；**进程退出后也要接得上**（`--resume`）。

**不解决**：压缩（`context.py` 的事）、并发（单进程一个 REPL 天然串行）、加密
（文件里就是对话原文，和终端回滚缓冲一个级别）。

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

每行带 `type`，以后加 `approval` / `snapshot` 不用迁移老文件；本版遇到不认识的
`type` 就跳过那一行（而不是拒绝整个文件）。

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

import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..core.textutil import strip_unencodable
from ..core.types import Message, Role, TextBlock, ToolCallBlock, ToolResultBlock, pair_span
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


@dataclass(slots=True)
class Session:
    """一个会话的全部状态：我是哪一串消息。

    怎么持久化归 `SessionStore`，串行归调度方（CLI 单进程串行）。这里只有数据和两个
    原地操作，所以构造一个 `Session` 不需要磁盘、不需要事件循环，测试里能直接造。
    """

    id: str
    messages: list[Message] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    preview: str = ""
    """文件里第一条有文本的 user 消息，压平成一行；`-l` 列表的标题。

    读回时顺手从文件头收集（`_read`），不单独落盘——消息本身就在文件里，存两份
    必然漂移。新开的会话没有它（空串）；`trim()` 裁历史不影响（收集发生在裁剪前）。
    """

    def append(self, *messages: Message) -> None:
        """追加一轮任务的**原始**消息。

        只追加、不替换：`context.fit()` 压过的形态是"发送时的视图"，不是历史
        （4.14 R1）。替换式写入会把早期消息永久抹掉。
        """
        self.messages.extend(messages)
        self.updated_at = time.time()

    def trim(self, limit: int) -> int:
        """裁到 `limit` 条以内，返回丢掉的条数。

        两条规则：

        1. `system` 永远不丢（它在最前，是整场对话的前提）；
        2. 丢 `assistant(tool_calls)` 时，把它后面连续的 `tool` 消息一起丢——留一半
           就是非法历史，下一次请求直接 400。这条配对规则在 `pair_span`（types.py）。
        """
        preserve = 1 if self.messages and self.messages[0].role == "system" else 0
        dropped = 0
        while len(self.messages) > limit and len(self.messages) > preserve:
            span = pair_span(self.messages, preserve)
            del self.messages[preserve : preserve + span]
            dropped += span
        return dropped


# ---------------------------------------------------------------------------
# 转换：Message ⇄ 一行 JSON
#
# 命名规则：`源_to_目标`，两端都写进名字里——`_encode_block` 那种写法读者看不出
# 编成什么，改一个参数类型就得回来看函数体。这里的目标统一叫 record：文件里的
# 一行、一个 dict，**不叫 dict**，因为 dict 是实现细节（以后换成 dataclass 或
# msgpack 时，函数名不该跟着改）。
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
    return {"role": message.role, "blocks": [_block_to_record(b) for b in message.content]}


def _record_to_block(raw: object) -> TextBlock | ToolCallBlock | ToolResultBlock | None:
    """一块 record → 一个内容块；不认识的类型返回 None（跳过这一块，保留同条消息的其余块）。"""
    if not isinstance(raw, dict):
        raise ValueError(f"内容块不是对象：{raw!r}")
    kind = raw.get("type")
    if kind == "text":
        return TextBlock(text=strip_unencodable(str(raw["text"])))
    if kind == "tool_call":
        return ToolCallBlock(
            id=str(raw["id"]),
            name=str(raw["name"]),
            arguments=strip_unencodable(str(raw["arguments"])),
        )
    if kind == "tool_result":
        return ToolResultBlock(
            tool_call_id=str(raw["tool_call_id"]),
            content=strip_unencodable(str(raw["content"])),
            is_error=bool(raw.get("is_error", False)),
        )
    log.warning("[session] 跳过未知内容块类型 %r（新版本写的？）", kind)
    return None


def _record_to_message(raw: object) -> Message:
    """一条 record → 一条消息。字段缺失让它抛 KeyError，由调用方按"坏行"处理。"""
    if not isinstance(raw, dict):
        raise ValueError(f"消息不是对象：{raw!r}")
    role = raw["role"]
    if role not in _ROLES:
        raise ValueError(f"未知角色：{role!r}")
    blocks = [_record_to_block(b) for b in cast(list[object], raw["blocks"])]
    return Message(role=cast(Role, role), content=tuple(b for b in blocks if b is not None))


# ---------------------------------------------------------------------------
# 会话目录：一个会话一个文件
# ---------------------------------------------------------------------------


class SessionStore:
    """会话文件的读写。一个 id ↔ 一个 `{id}.jsonl`，只追加。

    空会话不落文件：`open()` 只读，`save()` 才创建。否则 `--resume`（取最新）
    会翻到一堆一个字的空壳。
    """

    def __init__(
        self,
        directory: str | Path | None = None,
        *,
        max_messages: int = DEFAULT_MAX_MESSAGES,
    ) -> None:
        chosen = directory or os.environ.get(DIR_ENV) or DEFAULT_DIR
        self.directory = Path(chosen).expanduser()
        self._max_messages = max_messages

    def path(self, session_id: str) -> Path:
        """活动会话的文件路径。**先校验 id**：这个值会直接拼进文件名。"""
        if not _ID_RE.match(session_id):
            raise ValueError(
                f"非法会话 id：{session_id!r}"
                "（只允许字母、数字、'.' '_' '-'，须以字母或数字开头，最长 64）"
            )
        return self.directory / f"{session_id}.jsonl"

    def archived_path(self, session_id: str) -> Path:
        """归档会话的文件路径。校验和拼法都复用 `path()`，只换目录。"""
        return self.directory / ARCHIVED_DIR / self.path(session_id).name

    def open(self, session_id: str) -> Session:
        """读回一个**活动**会话；文件不存在就返回一个空会话（不建文件）。

        归档会话这里读不到——`--resume` / `--session` 只该看到活动区，
        归档区的读回用 `open_archived`。
        """
        if not self.path(session_id).exists():
            return Session(id=session_id)
        return self._read(self.path(session_id), session_id)

    def open_archived(self, session_id: str) -> Session:
        """读回一个**归档**会话；文件不存在就返回一个空会话。与 `open` 对称。"""
        if not self.archived_path(session_id).exists():
            return Session(id=session_id)
        return self._read(self.archived_path(session_id), session_id)

    def save(self, session: Session, *messages: Message) -> None:
        """把这一批新消息追加进 `session.id` 的文件，**再**更新内存。

        写的是消息，不是 `Session` 对象本身：id 在文件名里，时间戳在每一行里，
        `created_at` / `updated_at` 只是读回时算出来的派生值，没有单独落盘的必要。

        为什么要显式传 `*messages` 而不是只传 `session`：那样 store 就得自己记住
        "已经写到第几条"（一个游标），而 `Session.trim()` 是从头部删消息的，
        游标必须跟着改；漏改一次就会重写或漏写一段历史。这里让调用方交出
        "这批是新的"，不留第二份账。

        顺序是刻意的：写盘失败就抛异常，内存不动——反过来会造出"屏幕上续上了、
        重启后没了"的历史，那种不一致最难排查。一次 run 的所有消息拼成一次
        `write`，不会看到半批。
        """
        if not messages:
            return
        now = time.time()
        records = [
            {"type": "message", "ts": now, "message": _message_to_record(m)}
            for m in messages
        ]
        append_lines(self.path(session.id), records)
        session.append(*messages)

    def ids(self) -> list[str]:
        """现有**活动**会话 id，最近更新的排前面。

        归档区不在里面：glob 不递归，`archived/` 子目录天然被排除——`--resume` 接的
        最近会话、`:sessions` 的主列表都只看活动区，和 codex 的 resume picker 一致。
        """
        return self._ids_in(self.directory)

    def archived_ids(self) -> list[str]:
        """归档区的会话 id，最近更新的排前面。与 `ids` 对称，供 `-l` 的归档段用。"""
        return self._ids_in(self.directory / ARCHIVED_DIR)

    def _ids_in(self, directory: Path) -> list[str]:
        """扫一个目录里的 `*.jsonl`，按 mtime 从新到旧返回 stem（过白名单）。"""
        if not directory.exists():
            return []
        files = sorted(
            directory.glob("*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return [p.stem for p in files if _ID_RE.match(p.stem)]

    def latest(self) -> Session | None:
        """最近更新的那个活动会话；一个都没有就返回 None。`--resume` 不带 id 时用。"""
        ids = self.ids()
        return self.open(ids[0]) if ids else None

    def delete_session(self, session_id: str) -> bool:
        """永久删掉一个会话文件，活动区和归档区都找；删掉了返回 True。

        **不确认**：存储层不做交互，要不要问人是 CLI 的事（对齐 codex：`codex delete`
        在 CLI 层确认，存储层只管删）。找不到返回 False，调用方负责把话说清楚。
        """
        for candidate_path in (self.path(session_id), self.archived_path(session_id)):
            if candidate_path.exists():
                candidate_path.unlink()
                return True
        return False

    def archive_session(self, session_id: str) -> bool:
        """活动会话移进 `archived/`。只对活动区生效：归档区没有就返回 False。

        对齐 codex 的 `codex archive`：搜索范围只有 active。移动而不是复制——
        一个 id 永远只有一个文件，`delete_session` 和 `--resume` 才不会看到两份。
        """
        active_path = self.path(session_id)
        if not active_path.exists():
            return False
        archived_path = self.archived_path(session_id)
        archived_path.parent.mkdir(parents=True, exist_ok=True)
        active_path.rename(archived_path)
        return True

    def unarchive_session(self, session_id: str) -> bool:
        """归档会话移回活动区。只对归档区生效，对齐 codex 的 `codex unarchive`。

        活动区已有同名文件时 `rename` 会静默覆盖它，所以先拒掉——两边名字一样却内容
        不同，是"同一个 id 写了两次"的信号，静默覆盖会把历史抹掉。
        """
        archived_path = self.archived_path(session_id)
        if not archived_path.exists():
            return False
        active_path = self.path(session_id)
        if active_path.exists():
            raise FileExistsError(
                f"活动区已有会话 {session_id}，不能恢复同名的归档会话"
            )
        archived_path.rename(active_path)
        return True

    def fork_session(self, source_session_id: str, new_session_id: str) -> Session | None:
        """把 `source_session_id` 的历史复制成 `new_session_id` 的新会话；源不在活动区返回 None。

        对齐 codex 的 `codex fork <SESSION_ID>`：fork 源只有**活动**会话（归档的先
        `--unarchive`），fork 出的是个全新 id、历史完整复制的会话，之后两边各自追加
        互不影响。与 codex 的刻意差异：codex 的 fork 支持按 turn 裁剪（`last_turn_id` /
        `before_turn_id`），agentlab 不做——文件模型没有 turn 边界，要裁剪不如 fork
        完让 `trim()` 处理。

        为什么用 `shutil.copyfile` 而不是读回再写：fork 是文件级复制，不解析、不裁剪、
        不重写——坏行、未知 `type`、原始时间戳原样保留（读回时照旧跳过），复制出的
        历史和原会话逐字节相同。`copyfile` 不带 mtime，新文件的时间就是现在，
        `ids()` 里 fork 出来的会话自然排最前。
        """
        source_path = self.path(source_session_id)
        if not source_path.exists():
            return None
        shutil.copyfile(source_path, self.path(new_session_id))
        return self.open(new_session_id)

    def _read(self, session_path: Path, session_id: str) -> Session:
        """逐行读回。坏行记 warning 跳过，不整体失败（截断的最后一行是常态）。

        `session_path` 由调用方给出：`open` 传活动区的、`open_archived` 传归档区的，
        读回逻辑本身不知道也不关心文件躺在哪个目录。
        """
        messages: list[Message] = []
        stamps: list[float] = []
        bad = 0
        first_user_text = ""
        for line in iter_lines(session_path):
            try:
                record = cast(dict[str, object], json.loads(line))
                kind = record.get("type")
                if kind != "message":
                    raise ValueError(f"未知记录类型 {kind!r}")
                message = _record_to_message(record["message"])
            except (ValueError, KeyError, TypeError) as exc:
                bad += 1
                log.warning("[session] 跳过 %s 的坏行：%s", session_path.name, exc)
                continue
            if not first_user_text and message.role == "user":
                texts = [
                    block.text
                    for block in message.content
                    if isinstance(block, TextBlock)
                ]
                if texts:
                    first_user_text = " ".join(texts)
            messages.append(message)
            stamps.append(float(cast(float, record.get("ts") or 0.0)))

        session = Session(
            id=session_id,
            messages=messages,
            created_at=min(stamps) if stamps else time.time(),
            updated_at=max(stamps) if stamps else time.time(),
            preview=first_user_text,
        )
        dropped = session.trim(self._max_messages)
        if bad or dropped:
            log.info(
                "[session] %s 读回 %d 条（跳过坏行 %d，裁掉 %d）",
                session_id,
                len(session.messages),
                bad,
                dropped,
            )
        return session


__all__ = ["Session", "SessionStore", "DEFAULT_DIR", "DEFAULT_MAX_MESSAGES"]
