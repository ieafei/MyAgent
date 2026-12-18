# MyAgent

> 不用任何 agent 框架，从空目录开始、逐文件手写的生产级 agent。

**开发中，已完成 M12 会话管理。** `agentlab` 支持交互和单次任务，能流式回答、调用内置及 MCP 工具、保存并恢复会话。[架构评审 v2](docs/architecture-review.md) 的 A、B1–B4 阶段已完成，最新目录和验收记录见[当前进展](docs/progress.md)。

> 在可信工作区使用。Shell 命令根据策略放行、询问或拒绝，默认使用 Linux bubblewrap 沙箱。`--sandbox read-only` 只限制 Shell，文件工具仍可写入。同一会话目录内，活动和归档会话的 ID 全局唯一。

---

## 这是什么

目标是做一个能在**本机真实干活**的命令行 agent：给它一句自然语言，它自己看文件、跑命令、查资料、改东西、验证结果。**编程只是其中一类任务。**

```
$ agentlab "把 agentlab/ 里所有 print 换成 logging，然后跑测试"
  ↳ read_file   agentlab/llm/openai_compat.py
  ↳ edit_file   agentlab/llm/openai_compat.py
  ↳ shell       pytest -q
  ↳ 读失败输出 → 再改 → 通过

$ agentlab "把 ~/Downloads 里这个月的发票合并成一个 PDF，金额汇总进 expenses.csv"
  ↳ shell       pdftotext 发票_001.pdf -
  ↳ shell       qpdf --empty --pages *.pdf -- 发票_2026-11.pdf
  ↳ write_file  expenses.csv
  ↳ 3 张金额对不上 → 报告给你，不猜
```

它面向**本地单用户**。同一个终端可以连续执行多次任务，每次重建 Agent，历史由会话层保存。需要人工审批的 Shell 命令会在终端展示并等你确认。

## 为什么再造一个

现成的 agent 框架很多。这个项目的重点不是功能更强，而是**每一行都看得懂**：

- **不依赖任何 agent 框架**（LangChain / LlamaIndex / LangGraph / AutoGen 一律不用）
- **没有黑盒**：prompt 拼装、工具调用解析、上下文压缩、权限校验、错误分类，全部自己写
- **每个文件都能单独跑通、单独验证**，不是一次性生成一大堆然后祈祷它能跑

## 架构

一次任务从终端入口进入，装配层创建运行所需的客户端和工具，主循环负责决定下一步。

```text
cli/main.py           分发管理命令、单次任务和交互会话
  └─ assembly/        拼装提示词、构建客户端、注册工具、创建 Agent
       └─ core/agent.py
            ├─ core/context.py   每次请求前检查上下文预算
            ├─ llm/              请求模型、解析流式响应
            └─ tools/            校验参数、执行工具、按序返回结果

core/types.py 与 core/events.py 分别定义消息和过程事件
tools/mcp/ 负责 MCP 连接、协议交互和工具适配
storage/ 保存会话、运行用量、跨会话记忆和大输出副本
```

## 进度

| 阶段 | 已实现的能力 |
|---|---|
| M1–M3 | 数据契约、OpenAI 兼容客户端、工具注册表、文件工具和主循环 |
| M4–M6 | CLI、上下文压缩、Shell、fetch、会话落盘、用量汇总与输出存档 |
| M7–M9 | 流式输出、项目指令、命令审批规则与 bwrap 沙箱 |
| M10–M11 | Skills、MCP 与跨会话记忆 |
| M12 | 会话标题、指定 ID 恢复、分叉、归档、恢复归档和删除 |

2026-12-15 已加入部分敏感路径遮挡和 fetch 目标检查。[当前进展](docs/progress.md)记录已交付能力和待实施的修复。

## 快速开始

```bash
git clone <repo-url> MyAgent
cd MyAgent

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env      # 填入 AGENTLAB_API_KEY
```

默认 Shell 沙箱需要 Linux 上的 `bubblewrap`（`bwrap`）。缺少时会拒绝沙箱命令。

激活虚拟环境后，可运行 `agentlab` 或 `python -m agentlab.cli.main`。两种启动方式接受相同的参数。

```bash
agentlab                                    # 交互模式：历史落盘，下次 --resume 接上
agentlab --resume                           # 接着最近一个会话聊
agentlab --resume demo                       # 恢复已有的活动会话
agentlab --fork demo                         # 复制活动历史，以新 ID 继续
agentlab --archive demo                      # 归档，保留原 ID
agentlab --unarchive demo                    # 恢复归档后再续聊
agentlab --session demo "重构 fs.py"          # 接上活动会话；两区都没有该 ID 时新建
agentlab --list-sessions                    # 只列已有会话（id、条数、更新时间），列完退出
agentlab --stats                            # 打印运行账本汇总（次数 / 步数 / token / 缓存命中率）
agentlab --stats --session 20261201-212443  # 只看一个会话的账
agentlab "把 README 前 3 行概括一下"          # 一次性模式：跑完退出
agentlab -C ~/Downloads "整理这个月的发票"     # 换工作区根（不改你的 cwd）
agentlab --max-steps 20 -v "重构 fs.py"       # 放宽步数 + 打开 [loop]/[think] 日志
```

实际跑起来是这样（`agentlab "读一下 README.md 的前 3 行，用一句话概括"`）：

```
README.md 前 3 行是：# MyAgent、空行，以及一句引用语……

  ↳ read_file {"path": "README.md", "limit": 3} → 成功 · 94 字符

2 步 · in 2450 / out 119 · 缓存 2048 · 1434ms · deepseek-flash
```

交互里 `:help` 看命令、`:sessions` 列已有会话、`:reset` 换一个新会话（旧的留在磁盘）、`:q` 退出、Ctrl-C 只中断当前任务。会话文件在 `~/.agentlab/sessions/{id}.jsonl`，`AGENTLAB_SESSIONS` 可改目录。

**会话 ID** 在所有共用该目录的工作区和终端间共享。归档后不能用同一 ID 新建会话，先执行 `agentlab --unarchive ID`。删除会话会释放 ID，独立保存的用量记录仍按原 ID 统计。若旧版在两区留下同名历史，程序保留两份并拒绝删除或覆盖。可用 `agentlab --fork ID` 把活动历史复制到新 ID，原文件不变。

stdout 只有回答、轨迹、一行汇总；日志（`[loop]` / `[think]`）走 stderr。

## 文档

- [目标与实现方式](docs/goal-and-design.md) —— 定位、架构、设计决策、里程碑
- [架构评审与优化方案](docs/architecture-review.md) —— 复现记录、风险排序、分阶段改进与验收条件
- [当前进展](docs/progress.md) —— 到哪一步了、下一步做什么、变更记录
- [协作约定](docs/working-agreement.md) —— 怎么讲新生成的文件、怎么控复杂度、提交规范

## 技术栈

Python 3.11+ · httpx · jsonschema · rich · uv

## License

待定。
