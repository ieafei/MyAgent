# MyAgent

> 不用任何 agent 框架，从空目录开始、逐文件手写的生产级 agent。

`agentlab` 支持终端交互和单次任务，能流式回答、调用内置及 MCP 工具、保存并恢复会话。学习路线见[三阶段总纲](docs/goal-and-design.md)，查看[当前进度](docs/progress.md)可以从上次的课程继续。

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

## 能力对标

MyAgent 以 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 为能力对标项目。我们从上下文压缩、历史检索和长期记忆入手，逐步研究规划、任务委派，以及如何把验证过的操作流程保存成可复用的技能。每项能力都用具体任务检验，进度见[学习记录](docs/progress.md)。

参考仓库有独立的 Git 历史。运行 `agentlab` 无需安装 Hermes。在 MyAgent 根目录按需执行以下命令。

```bash
# 首次获取
git clone --depth 1 https://github.com/NousResearch/hermes-agent.git reference/hermes-agent
# 已有本地副本时更新
git -C reference/hermes-agent pull --ff-only
```

### 从源码运行 Hermes

在新的 Bash 终端中进入 `reference/hermes-agent/`。以下方式使用 Python 3.14 和 Hermes 自带的包管理器单独构建基础环境。首次构建需要联网，已有 `.venv` 时跳过构建步骤。

```bash
cd reference/hermes-agent
HERMES_HOME="$PWD/.hermes-runtime/home" HERMES_RUNTIME_DIR="$PWD/.hermes-runtime/tools" \
  python3.14 -m pm.build_env --source . --out .venv --python "$(command -v python3.14)"
```

在该目录中运行以下命令。模型配置保存在用户目录 `~/.hermes/`，与 MyAgent 的配置分开。

```bash
source .venv/bin/activate
hermes model    # 首次选择服务商、配置凭据和模型，后续可跳过
hermes --cli    # 启动交互式终端
```

退出对话后运行 `deactivate` 离开虚拟环境。若需要完整的开发工具链，参阅 [Hermes 开发环境说明](https://github.com/NousResearch/hermes-agent/blob/main/apps/docs/content/en/reference/package-management.md#developer-workflow)。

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
agentlab --check-policy "git push"          # 离线检查命令会被放行、询问还是拒绝
agentlab --sandbox read-only "运行测试"     # 仅约束 Shell 的写入权限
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

## 可选配置

- `AGENTLAB_API_KEY`、`AGENTLAB_BASE_URL` 和 `AGENTLAB_MODEL` 可在环境或 `.env` 中设置。工作区文件优先于 `~/.agentlab/.env`，已有环境变量优先。
- 工作区 `AGENTS.md` 和 `AGENTS.override.md` 提供项目指令。
- 每次提交任务时自动发现 `~/.agentlab/skills/<目录>/SKILL.md` 和工作区 `.agentlab/skills/<目录>/SKILL.md`。同名技能优先使用项目版本。
- `~/.agentlab/command_policy.rules` 配置命令前缀的 `allow`、`prompt`、`forbidden` 规则。可用缩进的 `?` 和 `!` 行写自检示例。
- `.agentlab/mcp.toml` 配置外部工具。用户级与项目级配置的合并规则见[存储与配置](docs/goal-and-design.md#415-用户级与项目级存储)。

### 让模型自动选择技能

例如，在 `~/.agentlab/skills/report/SKILL.md` 中写入以下内容。头部的 `description` 必须写成一行，描述清楚适用场景。省略 `name` 时使用目录名。

```markdown
---
name: report
description: 用户要求按团队规范生成资产审查报告时使用。
---
用一行列出资产名、审查结论和依据。缺少检查结果时写“待检查”。
```

在终端运行 `agentlab "请按团队规范生成资产审查报告，资产名是 Maple。"`，观察轨迹中是否出现 `view_skill {"name":"report"}`。同一交互会话里新增或修改技能，下一次提问就会重新发现。

系统提示词只列名称和简介。匹配后，模型可以调用 `view_skill` 读取指引，也可以按指引传入 `reference` 读取该技能 `references/` 下的文件。请使用普通文件和目录，技能读取不跟随符号链接。已读取的正文会作为工具结果进入会话历史。

## 文档

- [三阶段路线与设计](docs/goal-and-design.md) · Stage 1 数据保护、Stage 2 核心重构、Stage 3 Agent 特性学习
- [项目与学习进度](docs/progress.md) · 当前课程、下一步、实验结果、里程碑与验收记录
- [协作约定](docs/working-agreement.md) · 开发节奏、讲解方式、命名与提交规范

## 技术栈

Python 3.11+ · httpx · jsonschema · rich · uv

## License

待定。
