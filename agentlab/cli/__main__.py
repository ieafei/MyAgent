"""`python -m agentlab.cli` 的入口。和 `agentlab` console script 走同一条路。"""

from . import main

if __name__ == "__main__":  # pragma: no cover - 手动调试用
    raise SystemExit(main())
