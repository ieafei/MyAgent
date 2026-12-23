"""文件：大输出的副本。

工具结果进 prompt 前会被砍两次：工具自己按类型砍一次（`shell` 16000、`fetch` 12000），
注册表按 max_chars 截断（默认 24000 字符），最后上下文压缩会把工具
结果压到 300 字符。前两次是"少给一点"，第三次是"几乎不给"——而模型往往正要回头核对某个
长输出里的细节，它只能重新调一次工具，重新花一遍 token。

这个文件负责兜底：**被砍掉的内容不扔，写到工作区里，把路径告诉模型**。模型需要时用
`read_file` 把整段读回来，不必重跑命令。

三个设计点：

1. **放在工作区内**（`<root>/.agentlab/output_archive/`），不是 `~/.agentlab/`：`read_file` 的沙箱
   只管工作区，放外面就得给它开白名单——沙箱规则多一个例外，比多一个隐藏目录贵得多。
2. **文件名是内容哈希**：`write()` 是幂等的——同一份输出第二次落盘不重写（模型把同一个
   文件再读一遍就会这样），两次运行也不会互相覆盖。名字里的工具名只是给人看的。
3. **路径是相对工作区的**：绝对路径更长，而且模型能直接把它交给 `read_file`。

这里**不判断该不该落盘**——阈值在 `tools/base.py`（`truncate_output` 的调用方），这个文件
只回答"写到哪儿、叫什么"。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
import time
from pathlib import Path

log = logging.getLogger(__name__)

OUTPUT_ARCHIVE_DIRNAME = Path(".agentlab") / "output_archive"
"""工作区内的落盘目录。带点前缀，一眼能看出是机器生成物。"""

ARCHIVE_MAX_AGE_DAYS = 7
"""副本最多保留几天。它是中间产物：run 1 截断落盘、run 2 读回，价值窗口是
"最近几天"；过期不清理只会堆积。"""

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
"""文件名里只留这些：工具名本来都是 ASCII，正则只是不信任传入值。"""


_ARCHIVE_FILENAME = re.compile(r"[A-Za-z0-9_.-]+-([0-9a-f]{8})\.txt")


class OutputArchive:
    """把一段文本写到工作区里，返回它的相对路径。"""

    def __init__(self, root: str | Path, *, directory: Path = OUTPUT_ARCHIVE_DIRNAME) -> None:
        self.root = Path(root).expanduser().resolve()
        self.directory = self.root / directory
        self._prune_expired_archives()  # 每次 run 开头清一次（assemble 每 run 都新建实例）

    def _is_safe_directory(self) -> bool:
        """只在工作区的真实子目录操作，拒绝含链接或回退到上级的存档路径。"""
        return (
            self.directory != self.root
            and self.directory.is_relative_to(self.root)
            and self.directory.resolve() == self.directory
        )

    def write_output(self, text: str, *, label: str = "output") -> str | None:
        """写一份副本，返回相对工作区的路径；写不进去返回 `None`。

        写不进去不是致命错误：调用方照常把（截断后的）结果交给模型，只是失去了"全文
        还能读回来"这个好处。磁盘满、工作区只读都会走到这里，那时用户更关心的是
        "任务还能不能继续"，而不是"副本有没有落成"。
        """
        path = self.directory / self._build_archive_filename(text, label)
        try:
            if not self._is_safe_directory():
                return None
            self.directory.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("x", encoding="utf-8") as archive_file:
                    archive_file.write(text)
            except FileExistsError:
                # 同名也可能是被编辑过的副本。只复用内容一致的普通文件，并刷新保留期。
                metadata = path.lstat()
                content = text.encode("utf-8")
                if (
                    not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_size != len(content)
                    or path.read_bytes() != content
                ):
                    return None
                os.utime(path, follow_symlinks=False)
        except (OSError, RuntimeError) as error:
            log.warning("[output_archive] 副本写入失败（%s）：%s", path, error)
            return None
        return path.relative_to(self.root).as_posix()

    def _prune_expired_archives(self) -> None:
        """只清理过期且内容仍与文件名哈希匹配的副本。用户修改过的文件留在原处。"""
        try:
            if not self._is_safe_directory() or not self.directory.is_dir():
                return
            archive_paths = list(self.directory.iterdir())
        except (OSError, RuntimeError) as caught_error:
            log.warning("[output_archive] 无法检查存档目录：%s", caught_error)
            return
        expiration_cutoff = time.time() - ARCHIVE_MAX_AGE_DAYS * 86400
        for path in archive_paths:
            filename_match = _ARCHIVE_FILENAME.fullmatch(path.name)
            if filename_match is None:
                continue
            try:
                initial_file_stat = path.lstat()
                if (
                    not stat.S_ISREG(initial_file_stat.st_mode)
                    or initial_file_stat.st_mtime >= expiration_cutoff
                ):
                    continue
                with path.open("rb") as archive_file:
                    content_hash = hashlib.file_digest(archive_file, "sha1").hexdigest()[:8]
                # 核对期间被替换或重新引用的文件，留待下次再判断。
                current_file_stat = path.lstat()
                if (
                    content_hash == filename_match.group(1)
                    and os.path.samestat(initial_file_stat, current_file_stat)
                    and initial_file_stat.st_ctime_ns == current_file_stat.st_ctime_ns
                    and current_file_stat.st_mtime < expiration_cutoff
                ):
                    path.unlink()
            except OSError as caught_error:
                log.warning("[output_archive] 清理 %s 失败：%s", path, caught_error)

    def _build_archive_filename(self, text: str, label: str) -> str:
        """`<工具名>-<内容哈希前 8 位>.txt`：复用时另行确认内容。"""
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
        safe_label = _UNSAFE.sub("-", label).strip("-") or "output"
        return f"{safe_label}-{digest}.txt"


__all__ = ["OUTPUT_ARCHIVE_DIRNAME", "OutputArchive"]
