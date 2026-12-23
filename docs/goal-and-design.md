# MyAgent · 三阶段路线与设计

MyAgent 是一个从零手写的本地命令行 Agent，Python 包名为 `agentlab`。用户给出任务，模型选择工具、检查结果、调整下一步，直到能交付答案。项目重点是把这条决策过程写清楚，让每一步都能用实验验证。

采用本机单用户 CLI，交互与单次任务共用一套循环。编程和文件整理都可以通过工具完成。项目不依赖 Agent 框架，模型协议、工具调度、上下文和记忆都在仓库中实现。

**能力对标项目为 [Hermes Agent](https://github.com/NousResearch/hermes-agent)**。重点是让 Agent 在长任务中保留关键证据，在新会话中找到相关经验，并把验证过的做法复用到同类任务。保留 MyAgent 的本地 CLI 和独立实现，按任务效果决定采用哪些机制。

本文集中说明三个阶段的目标、设计取舍和学习方法。查当前进度、下一课和实测结果，见[进度记录](progress.md)。开发节奏和命名规则见[协作约定](working-agreement.md)。

| 阶段 | 核心问题 | 阅读入口 |
|---|---|---|
| [Stage 1 · 数据保护](#stage-1-数据保护) | 工具和会话如何安全地修改本地数据？ | 会话、文件、输出存档 |
| [Stage 2 · 核心重构](#stage-2-核心重构) | 哪些动作可以执行，下一次请求能看到什么？ | 主循环、上下文、记忆、MCP |
| [Stage 3 · Agent 特性学习](#stage-3-agent-特性学习) | 怎样改善 Agent 的决策，并验证效果？ | 3.1–3.7 七个专题 |
| [设计参考](#4-关键设计决策) | 一次任务在各模块之间如何流转？ | 消息、工具、生命周期和存储 |

M1–M12 是构建基础能力的产品里程碑。Stage 1–3 是在这些能力之上安排的重构与学习阶段。旧记录中的 A 对应 Stage 1，B1–B4 对应 Stage 2。

## Stage 1 数据保护

让 Agent 能够反复操作真实文件和会话。判断改动是否必要，先看它能否避免数据丢失、误覆盖或误删除。

| 范围 | 典型问题 | 设计与验收标准 |
|---|---|---|
| [会话](../agentlab/storage/session.py) | 归档后复用同一 ID，或两个终端同时追加历史 | 活动区和归档区共享 ID。保存前核对版本，冲突时保留已有数据。 |
| [工具调度](../agentlab/tools/registry.py)与[文件编辑](../agentlab/tools/builtin/fs.py) | 同批两次编辑互相覆盖，或者读取看到旧内容 | 连续只读操作可以并行。写操作按序执行，替换前核对版本。用“读 → 改 → 改 → 读”验证结果。 |
| [输出存档](../agentlab/storage/output_archive.py) | 清理过期副本时误删用户文件 | 只清理超过 7 天、命名符合规则且内容摘要匹配的普通副本。保留手工修改的文件和符号链接。 |

## Stage 2 核心重构

围绕一次用户任务，分别明确模型、工具和外部服务的行为边界。每批用一个能直接观察的场景检验。

| 批次 | 设计问题 | 验收标准 |
|---|---|---|
| B1 · [主循环](../agentlab/core/agent.py)与[流式解析](../agentlab/llm/openai_compat.py) | 模型返回了调用块，是否就该执行？ | 仅在 `tool_use`、调用 ID 有效且还有下一步时执行。最后一步、截断响应和不完整流均不触发工具。 |
| B2 · [上下文预算](../agentlab/core/context.py) | 工具回填使下一次请求超预算怎么办？ | 每次请求前估算消息量。先截短工具正文，再按组移除旧消息，保留调用与结果的配对。 |
| B3 · [记忆刷新](../agentlab/assembly/prompt.py) | 同一终端里刚保存的记忆何时可见？ | 每次用户提交任务时重新读记忆并组装提示词。下一次任务可以看到新记忆。 |
| B4 · [MCP 请求](../agentlab/tools/mcp/jsonrpc.py) | 等待超时后，远端是否已经执行？ | HTTP 发送前跳过已放弃的排队请求。已发出的调用超时后，提示结果未知，避免盲目重试。 |

目录与命名按调用关系整理。CLI 负责交互，装配层创建运行对象，主循环控制执行，工具层连接本机与外部服务。技术细节见下方设计参考。

## Stage 3 Agent 特性学习

每个专题按能独立运行的小改动拆课。每课先提出一个可验证的问题，记录 MyAgent 当前表现，再读本地 `reference/hermes-agent/` 的相关实现（[获取源码](../README.md#能力对标)）。当课完成对应的最小改动，固定任务、模型和预算，比较改动前后的效果，结合代码讲清取舍。按[协作约定](working-agreement.md#1-开发节奏)逐课推进，不把实现留到专题末尾。

| 专题 | 主题 | 要回答的问题 | 用 MyAgent 做什么实验 |
|---|---|---|---|
| 3.1 | **Context Engineering · 上下文工程** | 每次决策前，模型需要看到哪些信息？ | 控制消息预算，比较全文读取、按需检索和语义摘要保留了哪些证据。 |
| 3.2 | **RAG · 检索增强生成** | 如何从外部资料中找到相关证据，让模型据此回答并标明出处？ | 将 MyAgent 文档按章节切分并建立索引。用同一组问题对比关键词检索和向量检索，分别检查能否找对段落、回答是否有原文支持。 |
| 3.3 | **Memory · 记忆** | 哪些信息值得跨任务保留？何时应该更新或遗忘？ | 比较主动保存与任务结束时提炼候选记忆。在新会话中修改偏好，观察旧记忆是否造成干扰。 |
| 3.4 | **Planning · 规划** | 如何拆解目标，并根据工具反馈调整计划？ | 给同一任务设置一个会被工具结果推翻的前提，观察 Agent 会改计划还是重复尝试。 |
| 3.5 | **Multi-Agent · 多智能体协作** | 主 Agent 应委派什么，子 Agent 需要哪些上下文？ | 把两项独立调查分别交给子 Agent，比较共享完整历史与只传任务说明时的结果。 |
| 3.6 | **Reflection & Evaluation · 反思与评估** | Agent 如何发现自己的错误？怎样验证修正有效？ | 预先列出可核对的成功条件，比较首次回答、自查后回答和实际验证结果。 |
| 3.7 | **自我改进与技能复用** | 任务中验证过的做法，何时值得创建或更新技能？ | 从一次排错中提炼技能。换一组日志，在新会话中对比有无技能时的正确率和重复尝试次数，再用一个反例检查是否误用。 |

在 Hermes 源码中，先看 `tools/session_search_tool.py` 如何找回历史证据，再看 `tools/memory_tool.py` 如何维护长期事实，最后看 `tools/skill_manager_tool.py` 如何创建和更新操作流程。三个专题分别检查能否找到原文、能否纠正过期信息、能否在新任务中复用经验。

### 3.1 上下文工程课程

| 课程 | 学习问题 | 从哪里入手 |
|---|---|---|
| 3.1.1 上下文的组成与动态变化 | 模型在下一步能看到什么？ | 对照两次请求里的 `messages` 与 `tools`，区分工具声明、调用和结果。 |
| 3.1.2 上下文预算与 Token 管理 | 超出预算时哪些信息会消失？ | 用相同的四份日志改变预算，追踪用户约束与错误证据。 |
| 3.1.3 上下文选择与按需加载 | 哪些内容应当预先注入，哪些只需要给出位置？ | 比较全文读取、`grep` 后按行读取，以及用户级和项目级技能的加载方式。 |
| 3.1.4 语义压缩与任务交接摘要 | 怎样让模型压缩历史后仍能继续任务？ | 比较固定截断与保留目标、约束、进度、证据、待办的交接摘要。 |
| 3.1.5 上下文与长期记忆 | 哪些信息只在当前任务有用？ | 对比同一任务的下一步、同一会话的下一轮和全新会话。 |
| 3.1.6 上下文策略评估 | 哪种策略更适合给定任务？ | 固定任务和预算，对比正确率、证据保留、重复工具调用与 token 用量。 |
| 3.1.7 Part 1 · Context Selection | 模型怎样找到并读取适用的技能？ | 自动发现用户级和项目级技能，比较系统提示词大小，观察模型如何按需读取正文与参考资料。 |
| 3.1.7 Part 2 · Context Compression | 超预算时，哪些证据还留在会话里？ | 对照 Hermes 的活动历史与存档，比较连续追问、重启和分叉时的摘要次数与证据保留。 |

3.1.4 从 MyAgent 的 [compact_messages()](../agentlab/core/context.py) 和 Hermes 的 `agent/context_compressor.py` 中的 `ContextCompressor.compress()` 入手。跟踪 Hermes 何时裁剪工具输出、哪些首尾消息保留原文、哪些中间消息进入摘要。沿用四份日志，检查下一次请求能否同时保留“只分析，不修改文件”、第一份日志第 200 行的 E7 和已检查的文件范围。

## 4. 关键设计决策

终端由 `rich` 渲染，模型适配器使用 `httpx` 处理异步请求和流式响应，工具参数由 `jsonschema` 校验。依赖和入口以 [pyproject.toml](../pyproject.toml) 为准。

```text
cli/main.py → cli/repl.py → assembly/assemble.py · run_agent()
  ├─ assembly/prompt.py  组装系统提示词
  ├─ tools/registry.py   注册内置工具和 MCP 工具
  └─ core/agent.py · Agent.run()
       ├─ core/context.py       在模型请求前整理消息
       ├─ llm/openai_compat.py  发送请求并解析流式响应
       └─ tools/registry.py     执行调用，结果回填给下一步
cli/repl.py → storage/          追加本轮会话消息，记录用量
```

### 4.1 数据契约

[core/types.py](../agentlab/core/types.py) 定义消息、内容块和调用结果，只依赖标准库。客户端与工具通过这些类型和主循环交换数据。更换模型服务时，协议差异由适配器处理。

### 4.2 消息与停止原因

消息使用 `system`、`user`、`assistant`、`tool` 四种角色。内容块分为 `TextBlock`、`ToolCallBlock` 和 `ToolResultBlock`。工具参数 `arguments` 保留 JSON 字符串，由注册表解析和校验。

[适配器](../agentlab/llm/openai_compat.py) 将 `finish_reason` 的 `stop`、`tool_calls`、`length`、`content_filter` 分别映射为 `end_turn`、`tool_use`、`max_tokens`、`refusal`。流缺少结束标记或没有有效选项时，返回 `incomplete`。主循环据此判断能否执行工具。

### 4.3 过程与结果

`Message` 表达对话，`Event` 通知终端显示进度，`AgentResult` 汇总一次任务的结果。把流式增量和工具耗时留给界面，可以避免将重复的过程信息发回模型。

### 4.4 工具失败与反馈

工具参数错误、文件不存在等可处理的失败会变成工具结果。模型能看到具体原因，再决定补齐参数、改用其他工具或向用户说明限制。

### 4.5 参数校验

[ToolRegistry](../agentlab/tools/registry.py) 统一解析 JSON 并校验工具的参数 Schema。工具自身负责业务判断，例如文件路径是否在工作区内。

### 4.6 重试与副作用

模型请求失败时，客户端将错误交给调用方。流式输出已经显示给用户时，重新请求可能重复输出。工具超时也不代表远端没有执行，涉及写入时应先核对目标状态。

### 4.7 工具调度

连续的 `read_file`、`list_files`、`grep`、`view_skill` 最多 4 个并行。遇到写入或其他未明确允许并行的工具，先等前面的读取结束，再单独执行。后续读取等它完成后再开始。

### 4.8 工具结果配对

每个工具调用对应一条 `role=tool` 消息，靠 `tool_call_id` 配对。整批结果按调用顺序追加。[get_message_group_size()](../agentlab/core/types.py) 将含调用的 assistant 消息和紧随的工具结果视作一组，裁剪时一起处理。

### 4.9 上下文预算

[Agent.run()](../agentlab/core/agent.py) 每步从活动历史整理请求，默认预算为 24,000 token，只粗估消息。对照 Hermes Agent `91dbbc20` 的 [压缩区间](../reference/hermes-agent/agent/context_compressor_window.py#L186)、[近期消息预算](../reference/hermes-agent/agent/context_compressor_tail.py#L26)和[分项交接](../reference/hermes-agent/agent/context_compressor.py#L3579)，MyAgent 采用以下简化规则。

1. **选择区间**。[plan_summary()](../agentlab/core/context.py#L123) 只在超预算时工作。保留 system、首次压缩时的开场任务、本轮用户原话和最新一组消息。从末尾按调用组保留约一半预算的近期消息，目标上限 10,000 token，最新组单独超限也不拆。先尝试交接旧对话，再考虑本轮较早的工具组。
2. **生成交接**。在摘要请求的预算内选连续区间，原文放不下的组可以跳过，不能把跳过的组覆盖掉。每次无工具请求合并区间内已有摘要与新增证据，记录约束、证据来源、进度和不确定项。仅当正常结束、正文非空、无工具调用且更短时替换该区间。每次替换后重新计算预算和区间，满足预算、无可用区间、请求失败或结果未采用时停止。参考 Hermes 的 [max_attempts](../reference/hermes-agent/agent/agent_init.py#L1321)，MyAgent 在每次主模型请求前最多尝试 3 次。已有摘要本身的长度不计入新增内容门槛。每次返回的已知用量均计入总量。
3. **裁剪本次请求**。[compact_messages()](../agentlab/core/context.py#L219) 在独立列表里按需缩短工具结果，保留头尾，仍超预算时整组移除旧消息。保护 system、本轮用户原话及最近 8 条消息不被整条移除。保护区过大仍可能超预算。临时裁剪不写回会话。

Hermes 可以在规划阶段预裁工具，再用 `summary_view()` 还原摘要区间的工具原文。MyAgent 直接在活动消息上划分区间，摘要完成后才裁剪请求。摘要可能遗漏细节，原始记录的读取方式见 §4.14。

### 4.10 工具与工作区

文件工具解析真实路径并限制在工作区内。Shell 另有命令策略、按需审批和 bubblewrap 沙箱。`--sandbox read-only` 只限制 Shell。项目级 MCP 配置可启动外部进程，只在可信工作区启用。

### 4.11 工具声明与命名

`ToolDefinition` 描述模型能选择的工具，`Tool` 负责执行。跨格式转换函数以 `_源_to_目标` 表示方向，例如 `_messages_to_openai`。完整规则见[协作约定](working-agreement.md)。

### 4.12 工具输出与存档

`ToolResult` 包含 `content`、`is_error` 和 `truncated`。工具层默认对超过 24,000 **字符**的输出保留头尾，尽量按行截断。这个限制独立于 §4.9 的消息预算。

`view_skill` 设置 `archive_output = False`，技能正文仍作为工具结果返回给模型并进入会话历史，只跳过工作区的额外存档。其他工具启用存档时，超过 2,000 字符的输出会尝试在工作区保存全文。存档成功后将路径放在正文开头，让模型可以通过 `read_file` 按需取回。长文件优先使用 `offset` 和 `limit` 分页。

### 4.13 验证方法

用模拟响应固定工具选择，观察模型请求中的信息。用真实 CLI 任务检查模型是否选对工具、读懂结果并完成任务。两种实验分别记录条件与结果，详见[进度记录](progress.md)。

### 4.14 进程、会话与任务

| 生命周期 | 保存什么 | 何时刷新 |
|---|---|---|
| CLI 进程 | 通用规则和项目指令 | 进入对话时加载 |
| 会话 | 历史对话与工具调用、结果 | 追加至 JSONL，可跨进程恢复 |
| 单次任务 | 技能目录、系统提示词、客户端、工具注册表、Agent 和 MCP 连接 | 每次用户提交任务时组装，结束后关闭连接 |

对照 Hermes 默认的 [in_place](../reference/hermes-agent/hermes_cli/config_defaults.py#L666) 路径和 [archive_and_compact()](../reference/hermes-agent/persistence/sqlite/conversation/_store/messages.py#L862)。同一会话 ID 下保留可查的原始消息，后续推理接着压缩后的活动历史继续。Hermes 用 SQLite 事务更新活动标记，MyAgent 复用现有的目录锁、版本检查和追加式 JSONL。

- [CLI](../agentlab/cli/repl.py#L291) 从 `AgentResult.messages` 的最后一条 user 开始，追加本轮原始 `message` 行。此前的消息不重复追加。工具分页和输出上限仍然生效。
- 只有本轮采用新摘要并正常返回结果，才通过 [save_session()](../agentlab/storage/session.py#L326) 额外追加一行 `compaction`。这行保存完整的活动历史快照 `compacted_history`，包含摘要、保留的对话和最终回答。它不含动态 system 和临时裁剪结果。会话保存成功后，内存中的 `Session.messages` 同步切换到这份历史。
- [_read_session()](../agentlab/storage/session.py#L475) 把快照中的消息字典 `compacted_messages` 还原为 `compacted_history`，用它替换已读列表 `loaded_messages`，再追加后续原始消息。重开时默认按 60 条裁剪，尽量保留最近的摘要。旧文件没有压缩记录，照常回放。`get_session_transcript()` 忽略压缩记录和条数限制，供查阅原始消息。分叉仍复制完整文件。
- 每次产生新摘要会重复保存保留的近期消息，换取简单的恢复过程。JSONL 多行追加没有 SQLite 的事务保证。若末尾压缩记录截断，读回时跳过坏行，使用上一份有效记录和后续可读的原始消息。

**会话 ID 全局唯一**　同一个 `SessionStore.directory` 下，活动区 `{id}.jsonl` 与归档区 `archived/{id}.jsonl` 共用一套 ID。切换工作区不会改变它。使用不同的 `AGENTLAB_SESSIONS` 目录可以隔离历史。

| ID 当前状态 | `--session ID` | `--resume ID` | `--fork ID` | 管理操作 |
|---|---|---|---|---|
| 两区均无记录 | 新建，首次保存时落盘 | 拒绝 | 拒绝 | 找不到会话 |
| 仅活动区存在 | 续聊 | 续聊 | 复制到新 ID | 可归档或删除 |
| 仅归档区存在 | 提示先恢复 | 提示先恢复 | 提示先恢复 | 可恢复或删除 |
| 旧版两区同名 | 拒绝 | 拒绝 | 只复制活动历史 | 拒绝归档、恢复和删除，保留两份 |

`SessionStore` 统一判断 ID 归属。自动选名和分叉目标避开两区已用的 ID。归档、恢复只移动文件，删除释放 ID，不清除历史用量。CLI 不自行判断文件是否存在。显式 `--fork ID` 可救出旧版冲突中的活动历史，未指定 ID 时不会自动挑选冲突中的一份。

同一 Linux 主机的写操作使用短时目录锁，在锁内复查 ID 和文件版本，模型请求期间不持锁。空会话不写文件，也不预留 ID。两个终端同时选中空闲 ID 时，只有首次成功保存的一方创建历史，另一方收到冲突提示。已打开的历史若被替换、追加或删除，旧句柄不能继续追加。版本由文件元数据生成，JSONL 格式不变。

### 4.15 用户级与项目级存储

| 数据 | 位置与读取规则 |
|---|---|
| 会话与用量 | 默认使用 `~/.agentlab/sessions/` 和 `~/.agentlab/run_usage.jsonl`，可通过 `AGENTLAB_SESSIONS` 和 `AGENTLAB_RUN_USAGE` 指定位置。 |
| 环境变量 | 进程已有值优先，再读工作区 `.env`，最后由 `~/.agentlab/.env` 补全。 |
| 项目指令 | 依次拼接 `~/.agentlab/AGENTS.md`、工作区 `AGENTS.md` 和 `AGENTS.override.md`。 |
| 技能 | 合并 `~/.agentlab/skills/` 与工作区 `.agentlab/skills/`，同名以项目为准。[discover_skills()](../agentlab/assembly/skill_discovery.py) 每次任务只解析头部，系统提示词列出名称和简介。有技能时注册 [view_skill](../agentlab/tools/builtin/view_skill.py)，模型按名称读取指引，引用资料限于该技能的 `references/` 子目录。 |
| MCP | 合并 `~/.agentlab/mcp.toml` 与工作区 `.agentlab/mcp.toml`，同名服务以项目为准。 |
| 跨会话记忆 | `~/.agentlab/memories/MEMORY.md`，跨项目生效。 |
| 大输出存档 | 工作区 `.agentlab/output_archive/`，文件工具可按相对路径读取。 |

### 4.16 跨会话记忆

[build_system_prompt()](../agentlab/assembly/prompt.py) 每次任务开始时把技能目录和最新记忆追加在基础提示词之后。文件为空时也说明如何保存第一条记忆。同一任务内的多次模型请求复用这份提示词。

模型通过 [save_memory](../agentlab/tools/builtin/memory.py) 提交合并后的完整内容。[存储层](../agentlab/storage/memory_store.py) 读取全文，拒绝空内容或超过 8,000 字符的写入。项目规则由用户维护，跨会话记忆用于记录偏好和经验。
