"""assembly：装配层——把零件组装成可运行的 agent。

原来这些文件寄居在 `cli/` 里，导致 `cli` 包里装了两类东西（装配 + 界面）、名不副实。
2026-12-11 分家，三层结构从此显式化：

    core       运行时内核：数据契约、事件、上下文预算、主循环（不关心上下文从哪来）
    assembly   装配期工厂：读磁盘资源、拼 system prompt、造 client、建 Agent、注册工具
    cli        界面入口：REPL、流式渲染、审批交互

依赖方向单向：`cli → assembly → core / llm / tools / storage`。

装配期资源（skills / memory 的读路径）跟着装配层走——它们是"拼 system prompt 的
原料"，每次 run 启动时读一次，run 过程中不再参与；跟 core 里"每次 run 都在跑"的
运行时组件生命周期不同，所以不进 core。
"""
