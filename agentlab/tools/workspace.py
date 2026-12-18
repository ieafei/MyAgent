"""文件：工作区根目录与路径检查。

一开始这一小块住在 `builtin/fs.py` 里（叫 `_Workspace`），因为只有五个文件工具用它。
`shell` 出现后两边都需要同一套东西：把 root 的 expanduser / resolve / 存在性检查
写两遍，迟早会漂；而"根目录到底是哪个、能不能进去"只该有一个答案。

这里**只**回答"这个路径指向的东西在不在工作区里"，不回答"该不该让模型碰"。
后者是 4.10 的审批层，见 `fs.py` 与 `shell.py` 的文件头。
"""

from __future__ import annotations

from pathlib import Path

from agentlab.tools.base import ToolError

IGNORE_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".idea",
        ".vscode",
        "dist",
        "build",
        ".agentlab",
    }
)
"""遍历时跳过的目录：依赖、缓存、版本库内部，以及 `.agentlab`（输出存档放这儿）。

不跳过的话，grep 一次会扫进几万个 .venv 文件，既慢又把真正的命中淹没在噪音里。
"""

MAX_SCAN_FILES = 2000
"""一次搜索最多看多少个文件。超出后由调用方在结果里说明"被截断"。"""


class Workspace:
    """一整套工具共用的根目录与路径检查。

    单独一个类而不是自由函数，是因为"根目录"要跟着工具实例走：
    同一个进程里可以同时开两个工作区（两个会话），互不影响。
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise ValueError(f"工作区根目录不存在或不是目录：{self.root}")

    def get_display_path(self, path: Path) -> str:
        """给模型看的路径：工作区内一律转成相对路径。

        绝对路径更长，也会暴露本机目录结构；模型只用相对路径就够了。
        工作区外的路径原样返回——正常流程到不了这里（resolve_path() 已拦越界），
        而越界报错里确实会出现工作区根，那是排查越界必需的信息。
        """
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:  # 理论上到不了：resolve() 已经拦过越界
            return str(path)

    def resolve_path(self, input_path: str) -> Path:
        """相对路径按工作区解析；解析后必须仍在工作区内，否则 ToolError。

        `resolve()` 会跟穿符号链接，所以"根目录里放一个指向 /etc/passwd 的软链接"
        也会在这里被拦住——只比较字符串前缀拦不住这种。

        这是**功能边界**，不是权限边界：它只回答"这个路径指向的文件在不在工作区里"，
        不回答"该不该让模型碰"。后者见文件开头的说明。
        """
        if not input_path.strip():
            raise ToolError('path 不能为空；指工作区根目录请用 "."')
        candidate = Path(input_path).expanduser()
        resolved_path = (candidate if candidate.is_absolute() else self.root / candidate).resolve()
        try:
            resolved_path.relative_to(self.root)
        except ValueError:
            raise ToolError(
                f"路径越界：{input_path!r} 解析后是 {resolved_path}，不在工作区 {self.root} 内。"
                "请改用相对工作区的路径，例如 agentlab/core/types.py。"
            ) from None
        return resolved_path

    def list_matching_files(self, base: Path, pattern: str | None) -> list[Path]:
        """base 之下符合 pattern 的文件：已跳过忽略目录、已排序、有上限。

        排序是为了输出稳定：`rglob` 的顺序依赖文件系统，同样的搜索两次跑出不同顺序，
        模型会以为工作区变了。
        """
        if base.is_file():
            return [base]
        matching_files = [
            path
            for path in base.rglob(pattern or "*")
            if path.is_file()
            and not any(part in IGNORE_DIRS for part in path.relative_to(self.root).parts)
        ]
        return sorted(matching_files)[:MAX_SCAN_FILES]


__all__ = ["IGNORE_DIRS", "MAX_SCAN_FILES", "Workspace"]
