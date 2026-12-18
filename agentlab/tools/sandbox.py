"""沙箱：把 shell 命令包进一个 OS 级隔离环境（对齐 codex 的 sandbox 语义）。

只做 Linux、只用 bubblewrap（bwrap）：命令被关进新的 mount + user + network 等
命名空间，文件系统重拼成「整个根只读 + 工作区可写（workspace-write 时）+ /tmp
内存盘 + 家目录敏感路径挡读」，网络断开。这是「物理隔离」——不是检查命令字符串，
而是让命令碰不到不该碰的东西。

三档模式（codex `SandboxMode`）：

- `read-only`：整个文件系统只读，工作区也写不了；
- `workspace-write`：工作区可写，其余只读；
- `danger-full-access`：不套沙箱，裸跑（等价于原来的 create_subprocess_shell）。

沙箱两档还统一挡读 `DEFAULT_DENY_READ_PATHS`（`--ro-bind / /` 只挡写不挡读，
`cat ~/.ssh/id_rsa` 照样能读走——「整个根可读」保的是完整性，这里补上机密性）。
`danger-full-access` 是用户显式选的全开模式，不挡。

它只管「把命令拼成要 spawn 的 argv」，不 spawn、不执行——那是 shell.py 的事。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Literal

SandboxMode = Literal["read-only", "workspace-write", "danger-full-access"]

DEFAULT_DENY_READ_PATHS: tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".netrc",
    ".git-credentials",
    ".docker/config.json",
)
"""沙箱默认挡读的家目录敏感路径（相对家目录），对齐 codex 的
`[permissions.filesystem] deny_read` 语义。与 codex 的刻意差异：codex 的清单来自
requirements / config 配置层且支持 glob，agentlab 没有 config 体系，先做内建
默认——这几个是 Linux 上最标准的秘密存放点；其余（`.kube/config`、云 CLI 凭据
目录等）按实际需要往这里扩。
"""


class SandboxUnavailableError(RuntimeError):
    """当前模式要沙箱，但系统里没有 bwrap。fail-closed：拒绝执行而非裸跑。"""


def build_sandbox_argv(
    command: str,
    mode: SandboxMode,
    workspace_root: Path,
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """把命令包成可直接 spawn 的 argv 列表和要传给子进程的 fd。

    返回 `(argv, bind_data_fds)`：`bind_data_fds` 是文件类 deny 掩码打开的
    `/dev/null` fd（`--ro-bind-data` 的参数）。契约：spawn 时必须把 fd 们作为
    `pass_fds` 传给子进程，spawn 之后父进程侧逐个 `os.close`——子进程已 dup，
    父进程留着就是泄漏。这段契约同时写在调用方 `shell.py` 的注释里。

    `danger-full-access` 返回裸跑版（/bin/sh -c command）；其余模式返回
    bwrap + 隔离 flags + /bin/sh -c command。缺 bwrap 抛 SandboxUnavailableError。
    """
    if mode == "danger-full-access":
        return ("/bin/sh", "-c", command), ()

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

    # deny 掩码必须排在 workspace bind 之后：bwrap 后挂的优先，若 workspace 是
    # deny 路径的祖先（比如在 home 目录启动），先绑 workspace 会把真实秘密一起
    # 带回来，deny 掩码盖在它上面才生效。
    home_directory = Path.home()
    bind_data_fds: list[int] = []
    for relative_deny_path in DEFAULT_DENY_READ_PATHS:
        deny_path = home_directory / relative_deny_path
        if deny_path == workspace_path or workspace_path.is_relative_to(deny_path):
            # 不挡工作区自己（用户把项目放在被挡路径里属于自找，但不能整块挡死）；
            # 路径不存在也没得挡（~/.aws 很多人没有），跳过。
            continue
        if deny_path.is_dir():
            # 空 tmpfs + 权限 000 盖住：读和列目录都失败。--remount-ro 把 tmpfs
            # 冻结（连写都不行）。参数序列对齐 codex append_existing_unreadable_path_args。
            argv += [
                "--perms", "000",
                "--tmpfs", str(deny_path),
                "--remount-ro", str(deny_path),
            ]
        elif deny_path.is_file():
            # 文件绑空数据源：读了是空串而不是真内容（~/.netrc、~/.docker/config.json）。
            # 用 --ro-bind-data 而不是 --ro-bind /dev/null：实测（2026-12-15）bind
            # /dev/null 的设备节点在 user namespace 里 open 报 Permission denied，
            # tmpfs 挂文件路径会把文件变成目录——bind-data 是 codex 的同款做法。
            null_fd = os.open("/dev/null", os.O_RDONLY)
            bind_data_fds.append(null_fd)
            argv += ["--ro-bind-data", str(null_fd), str(deny_path)]
    argv += ["--chdir", str(workspace_path), "--", "/bin/sh", "-c", command]
    return tuple(argv), tuple(bind_data_fds)


__all__ = ["SandboxMode", "SandboxUnavailableError", "build_sandbox_argv"]
