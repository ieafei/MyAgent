"""沙箱：把 shell 命令包进一个 OS 级隔离环境（对齐 codex 的 sandbox 语义）。

只做 Linux、只用 bubblewrap（bwrap）：命令被关进新的 mount + user + network 等
命名空间，文件系统重拼成「整个根只读 + 工作区可写（workspace-write 时）+ /tmp
内存盘」，网络断开。这是「物理隔离」——不是检查命令字符串，而是让命令碰不到
不该碰的东西。

三档模式（codex `SandboxMode`）：

- `read-only`：整个文件系统只读，工作区也写不了；
- `workspace-write`：工作区可写，其余只读；
- `danger-full-access`：不套沙箱，裸跑（等价于原来的 create_subprocess_shell）。

它只管「把命令拼成要 spawn 的 argv」，不 spawn、不执行——那是 shell.py 的事。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

SandboxMode = Literal["read-only", "workspace-write", "danger-full-access"]


class SandboxUnavailableError(RuntimeError):
    """当前模式要沙箱，但系统里没有 bwrap。fail-closed：拒绝执行而非裸跑。"""


def build_sandbox_argv(
    command: str,
    mode: SandboxMode,
    workspace_root: Path,
) -> tuple[str, ...]:
    """把命令包成可直接 spawn 的 argv 列表。

    `danger-full-access` 返回裸跑版（/bin/sh -c command）；其余模式返回
    bwrap + 隔离 flags + /bin/sh -c command。缺 bwrap 抛 SandboxUnavailableError。
    """
    if mode == "danger-full-access":
        return ("/bin/sh", "-c", command)

    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise SandboxUnavailableError(
            "沙箱需要 bubblewrap（bwrap），但系统里没找到；"
            "请用包管理器安装（如 apt install bubblewrap），"
            "或改用 --sandbox danger-full-access 裸跑"
        )

    workspace_path = workspace_root.resolve()
    argv = [
        bwrap,
        "--unshare-all",  # mount + user + network + pid 等全部隔离
        "--ro-bind", "/", "/",  # 整个根只读
        "--tmpfs", "/tmp",  # /tmp 给内存盘（可写但空、退出即失）
        "--proc", "/proc",  # 独立 procfs
        "--dev", "/dev",  # 最小 dev（null/zero/urandom/tty），不暴露真实磁盘设备
    ]
    if mode == "workspace-write":
        # 在「只读的 /」之上，把工作区覆盖挂成可写。
        argv += ["--bind", str(workspace_path), str(workspace_path)]
    # read-only 不额外挂载：工作区也随 / 一起只读。
    argv += ["--chdir", str(workspace_path), "--", "/bin/sh", "-c", command]
    return tuple(argv)


__all__ = ["SandboxMode", "SandboxUnavailableError", "build_sandbox_argv"]
