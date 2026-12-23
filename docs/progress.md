# MyAgent · 项目与学习进度

> 更新于 2026-12-23 · 路线和设计见[三阶段总纲](goal-and-design.md)，开发方式见[协作约定](working-agreement.md)。

**当前进度 · 3.2 RAG 检索增强生成**　3.2.3 已为小节检索结果逐行标注原文位置，并将工具提示移到正文之前。同一道题各跑三次，三条调度规则的正确引用合计从 5/9 提高到 9/9。

**下一步**　3.2.3 答疑。下一课可以回到 3.2.2 的反例，研究怎样同时利用“跨会话记忆”和“存储位置”两个线索找对小节。

**当前对标项目为 [Hermes Agent](https://github.com/NousResearch/hermes-agent)**。本地参考版本为 `91dbbc20`，获取和运行方式见 [README](../README.md#能力对标)。早期开发笔记和验收记录中的 Codex 对照仅说明当时的设计来源。

| 阶段 | 进度 | 记录 |
|---|---|---|
| 基础能力 M1–M12 | 已完成 | [里程碑](#4-里程碑) |
| Stage 1 · 数据保护（A） | 已完成 | [会话、同批编辑、输出存档](#stage-1-验收) |
| Stage 2 · 核心重构（B1–B4） | 已完成 | [四批验收与目录、命名调整](#stage-2-验收) |
| Stage 3 · Agent 特性学习 | 进行中 | [3.1 上下文工程](#stage-3-学习记录)已讲完。[3.2 RAG](#321-按小节取回证据)进行中，3.3 至 3.7 尚未开始。 |

快速查阅 · [运行现状](#1-状态快照) · [目录](#2-目录现状) · [早期实现记录](#3-早期实现记录) · [变更记录](#6-变更记录) · [已知问题](#7-已知问题) · [运行说明](../README.md#快速开始)

## Stage 3 学习记录

这里的 3.1.x、3.2.x 是课程编号。下文第 3 节的 3.x 是历史开发笔记编号。参见[第三阶段总纲](goal-and-design.md#stage-3-agent-特性学习)和[上下文工程课程](goal-and-design.md#31-上下文工程课程)。

| 课程 | 进度 | 实验结论或学习重点 |
|---|---|---|
| 3.1.1 上下文的组成与动态变化 | 已讲完 | 工具执行成功后，还要检查证据是否进入下一次请求。 |
| 3.1.2 上下文预算与 Token 管理 | 已讲完 | 保护最近消息仍可能丢失关键证据和原始指令。 |
| [3.1.3 上下文选择与按需加载](#313-上下文选择与按需加载) | 已讲完 | 信息位置已知时直接读取，未知时先定位。区分程序读入文件与模型看到正文。 |
| [3.1.4 语义压缩与任务交接摘要](#314-语义压缩与任务交接摘要) | 已讲完 | 摘要要读到原始证据。保留用户原话，用工具结果核对进度。 |
| [3.1.5 上下文与长期记忆](#315-上下文与长期记忆) | 已讲完 | 区分历史回放和记忆注入，按任务范围与证据时效决定是否沿用。 |
| [3.1.6 上下文策略评估](#316-上下文策略评估) | 已讲完 | 分开测证据、答案和执行成本。检索后补读能取回关联字段，摘要调用也要计入成本。 |
| [3.1.7 Part 1 · Context Selection](#317-上下文工程实战) | 已理解 | 自动发现技能，只注入名称和简介，按需读取正文和参考资料。 |
| 3.1.7 Part 2 · Context Compression | 已讲完 | 摘要更新活动历史。本地裁剪只影响当次请求，保留调用关系仍可能丢失正文中的证据。 |
| [3.2.1 按小节取回证据](#321-按小节取回证据) | 已讲完并实测 | 增加命中条数上限仍只拿到标题。按节返回后，模型引用第 143、145 行回答了两问。 |
| [3.2.2 小节排序与 Top-K](#322-小节排序与-top-k) | 已讲完并实测 | 先按标题、正文区分优先级，再取前 K 节。分别核对检索结果、回答和引用。 |
| [3.2.3 证据与行号](#323-证据与行号) | 已讲完并实测 | 原文逐行编号，工具提示单独放在前面。分别检查所问事实的引用和额外错引。 |

> 3.1.1–3.1.6 记录改造前的行为。旧版 `inject_body` 与固定截断逻辑可用 `git show bf1aac7:agentlab/assembly/skills.py` 和 `git show bf1aac7:agentlab/core/context.py` 查看。

### 3.1.1 模型在下一步能看到什么

本课使用当时的架构评审第 5 节作为检索样本。题目针对评审中的三个原始方向，当前课程以[第三阶段总纲](goal-and-design.md#stage-3-agent-特性学习)为准。旧样本保存在 Git 提交 `9aa24aa` 中，可以在仓库根目录运行下面的命令核对原文。

```bash
git show 9aa24aa:docs/architecture-review.md | sed -n '140,161p'
```

**上下文工程，就是在每次模型调用前，选择和组织它做下一步决定所需的信息。** 先从一个可核对的问题入手。

> 架构评审第 5 节列出了哪三个学习方向？

这道题问的是评审当时的三个方向。答案在文档末尾，第 144、150、156 行。假如 `read_file` 成功读完了文件，模型一定能看到这三行吗？

#### 一次任务，两次请求

在空历史下，模拟第一步选择工具，第二步根据结果回答。下面是离线实验中捕获的请求，省略了正文和生成参数。

```text
请求 1   messages = [system, user]                    tools = 8 个工具定义
请求 2   messages = [system, user, assistant, tool]   tools = 8 个工具定义
```

从第二次请求往回看，三个容易混淆的字段各有用途。

| 字段 | 在本题里告诉模型什么 | 由谁提供 |
|---|---|---|
| `tools` | 可以调用 `grep`，需要传哪些参数 | [工具注册表](../agentlab/tools/registry.py)提供名称、说明和参数定义 |
| `assistant.tool_calls` | 上一步选择了哪个工具、查了什么 | [主循环](../agentlab/core/agent.py)保留模型发出的调用 |
| `role=tool` 的 `content` | 实际找到了哪些标题和行号 | [文件工具](../agentlab/tools/builtin/fs.py)执行后回填，通过 `tool_call_id` 与调用配对 |

两次请求中的 `system` 都来自[提示词装配](../agentlab/assembly/prompt.py)。通用规则、项目指令和技能目录在进入对话时加载，跨会话记忆在每次用户提交任务时重读。同一任务内的多次模型调用复用这份提示词。续聊时，历史消息也会进入候选上下文。

#### 读到了，为什么还会看不到

[Agent.run()](../agentlab/core/agent.py#L122) 在每次请求前都会执行下面这段逻辑，省略日志。

```python
compaction = compact_messages(messages, max_tokens=self.max_context_tokens)
if compaction.has_changes:
    messages = compaction.messages
```

工具执行完，结果先进入 `messages`。下一步发请求前，[compact_messages()](../agentlab/core/context.py#L82) 会估算消息长度。一旦超出预算，长工具结果就只保留开头 300 个字符和原长度说明，刚返回的结果也会被处理。仍然超预算时，才从最早的消息开始按组删除，保护 system 和最近的消息。

因此，**保留了一条工具消息，不代表保留了回答问题所需的那几行。**

#### 对照实验

在 `9aa24aa` 上用空历史、默认提示词和 8 个内置工具运行 `run_agent()`。用 `httpx.MockTransport` 模拟模型的流式响应，固定第一步调用的工具，截取第二次请求的 JSON。文件读取、搜索、压缩和请求序列化均走项目代码。

| 消息预算（估算 token） | 第一步怎么查 | 第二次请求中工具正文的字符数 | 保留的目标标题 |
|---:|---|---:|---:|
| 24,000（默认） | `read_file` 读全文 | 6,543 | 3/3 |
| 1,000 | `read_file` 读全文 | 317 | 0/3 |
| 1,000 | `grep` 搜索 `^### 5\.` | 169 | 3/3 |
| 1,000 | `read_file(offset=140, limit=22)` | 950 | 3/3 |

以下按原样本的行号列出 `grep` 命中的标题。

```text
匹配 3 处：
旧评审第 144 行  ### 5.1 Context engineering
旧评审第 150 行  ### 5.2 Memory
旧评审第 156 行  ### 5.3 Multi agent
```

这里有两个边界。第一，[请求适配器](../agentlab/llm/openai_compat.py#L467)把 `tools` 与 `messages` 分开发送，当前预算只粗估后者。第二，实验测的是证据有没有进入请求，无法据此判断真实模型会主动选哪个工具或能否答对。

#### 换一道题

把问题改成“评审第 5 节里，多智能体协作有哪些可深入研究的问题？”。三个标题只能告诉我们去哪里找。保持 1,000 token 的消息预算，先用 `grep` 定位，再用 `read_file(offset=156, limit=5)` 读取对应段落。第三次请求里，两次工具结果都在。

```text
请求 3   messages = [system, user, assistant, tool, assistant, tool]
第一个 tool   169 字符，指出 5.3 从第 156 行开始
第二个 tool   336 字符，给出第 156–160 行，包含任务委派、上下文隔离和结果回传
```

问标题时，搜索结果已经足够。问具体设计时，同一份搜索结果就成了下一次读取的线索。判断上下文是否够用，可以先问一句“凭眼前这些信息，能完整回答用户的问题吗？”

### 3.1.2 上下文预算与 Token 管理

沿用 [Agent.run()](../agentlab/core/agent.py#L122) 每步请求前的处理顺序，离线构造消息并逐次调用 [compact_messages()](../agentlab/core/context.py#L82)。只检查消息内容，不调用模型。

> 只分析，不修改文件。找出四份日志中的第一处错误。

系统消息为 `你是项目助手。`。依次模拟读取 `1.log` 到 `4.log`，每份 1,000 字符，第一份第 200 行为 `错误 E7`，其余行为“正常记录”加换行。每次追加一条 assistant 调用和一条 tool 结果，再用上一步压缩后的消息继续。

| 消息预算 | 读完四份日志后的估算 token | 用户原始指令 | 错误 E7 |
|---:|---:|---|---|
| 24,000 | 2,117 | 保留 | 保留 |
| 1,000 | 749 | 保留 | 丢失 |
| 740 | 732 | 丢失 | 丢失 |
| 500 | 732 | 丢失 | 丢失 |

预算为 1,000 时，读完第二份日志，估算值从 1,071 降到 387。第一份日志末尾的 E7 在这一步消失。预算为 740 时，四次调用及结果恰好占满最近 8 条消息，最早的用户指令被删除。预算降到 500 时，受保护的消息仍占约 732 token。

**实验结论**　按时间和长度裁剪可以减少输入，但不能保证保留任务目标、约束和关键证据。估算也不包含工具定义。以上是现有策略的行为记录，本课没有改动运行代码。

### 3.1.3 上下文选择与按需加载

3.1.2 研究消息超预算后怎么裁剪。这一课把决策提前到调用工具之前，先判断下一步需要哪些证据，以及怎样取得它们。

#### 实验一 · 用同一个问题比较四种读取方式

> docs/goal-and-design.md 的跨会话记忆一节中，什么时候刷新记忆，每次写入的上限是多少？

在临时工作区复制当时的[总纲](goal-and-design.md#416-跨会话记忆)（177 行），以空历史和 8 个内置工具运行 `run_agent()`。使用 `httpx.MockTransport` 固定模型的工具选择，文件读取、预算处理和请求构建都走项目代码。检查最后一次请求是否同时包含“每次任务开始时把最新记忆”和“8,000 字符”。

| 读取策略 | 默认预算下每次请求的估算 token | 累计估算 | 单次预算改为 1,000 后的结果 |
|---|---|---:|---|
| 把全文附在用户问题后 | 4,264 | 4,264 | 两条证据都在，单次仍达 4,264，超过预算 |
| `read_file` 读取全文 | 422 → 4,317 | 4,739 | 7,727 字符的工具正文只剩 317 字符，两条证据都丢失 |
| `grep` 定位，再读 5 行 | 422 → 490 → 712 | 1,624 | 两条证据都在，每次请求均在预算内 |
| 已知位置，直接读 5 行 | 422 → 644 | 1,066 | 两条证据都在，每次请求均在预算内 |

默认预算为每次请求 24,000。表中只统计 [compact_messages()](../agentlab/core/context.py#L82) 返回的消息估算量，不含工具声明、模型输出和缓存计费。累计值用来比较各次请求重复携带的消息量。模拟响应只能验证信息是否可见，无法判断模型会不会主动选对策略。

搜索 `^### .*跨会话记忆` 得到第 173 行。下一步用 `read_file(offset=173, limit=5)` 带回该节。最后一次请求里同时保留了 51 字符的搜索结果和 355 字符的局部正文。如果已知行号，直接读能省一次往返。文件修改后，旧行号可能失效，需要重新定位。

#### 实验二 · 模型什么时候能看到技能正文

在隔离的用户目录和工作区分别创建示例技能。用户级 `report` 正文含 `REPORT-07`，项目级 `lod` 正文含 `LOD-42` 并指向 `references/list.md`。清单中有 `MATERIAL-19`。三个标记只用于辨认内容来源。

| 请求时机 | 用户级正文 | 项目级正文 | 项目参考清单 |
|---|---|---|---|
| 首次请求 | 可见 | 仅名称、简介和路径 | 不可见 |
| 读取项目 `SKILL.md` 后 | 可见 | 可见 | 仅有正文给出的路径 |
| 读取 `references/list.md` 后 | 可见 | 可见 | 可见 |

旧版扫描技能目录时，Python 已读过两份文件。决定模型能看到什么的是 `inject_body` 和 [`_build_skills_section()`](../agentlab/assembly/prompt.py#L60)。项目级正文按需读取。用户目录在本次工作区之外，直接调用 `read_file` 返回“路径越界”，所以装配层提前注入用户级正文。代价是本次任务只需要 `lod`，每次请求仍携带 `report` 正文。

对照 Hermes 的 `tools/skills_tool.py`，`skills_list()` 提供技能名称和简介，`skill_view()` 读取选中技能的正文并列出关联文件。普通资料可以按行取证。选中技能后应读完整指引，再按任务选择引用资料，避免遗漏适用条件。

**判断方法**　把做第一步决定必需的信息放进初始请求。对其余内容，先提供足以判断用途的简介和可访问的位置。只有模型确实能按这个位置取回正文，按需加载才可行。

### 3.1.4 语义压缩与任务交接摘要

> 只分析，不修改文件。找出四份日志中的第一处错误。

沿用 3.1.2 的四份日志，按文件编号、行号排序。假设换一个模型接手，它能否根据压缩后的消息给出错误原文、位置，并说清还有什么需要查？

#### 为什么摘要要看到原文

只把 `1.log` 第 200 行的 `错误 E7` 改成等长的 `错误 E8`。分别按 1,000 token 预算逐步执行 [compact_messages()](../agentlab/core/context.py#L82)。读完第二份日志时，消息估算从 1,071 降到 387，[固定截断](../agentlab/core/context.py#L142)只留工具正文的前 300 字符。四份读完后，用 [请求适配器](../agentlab/llm/openai_compat.py#L87) 转换两组历史，得到的 `messages` 完全相同。此时再总结这份历史，模型也无法分辨 E7 和 E8，除非重新取证。

Hermes `91dbbc20` 的 [compress()](https://github.com/NousResearch/hermes-agent/blob/91dbbc20873b5081cee2561534730979d12fc2f7/agent/context_compressor.py#L4817) 先用裁剪副本划分首部、中间、尾部。[summary_view()](https://github.com/NousResearch/hermes-agent/blob/91dbbc20873b5081cee2561534730979d12fc2f7/agent/context_compressor_window.py#L29) 将待摘要区间内的 `read_file` 结果换回原文，再生成交接摘要，最后拼回首尾。单独调用这个函数，把两份工具结果都裁成 300 字符，只选第一组调用和结果进入摘要区间，得到以下输出。

```text
                      1.log           2.log
裁剪副本              300 字符，无 E7  300 字符
交给摘要器的视图    1,000 字符，有 E7  300 字符
```

#### 让模型接手

在临时脚本中固定四次读取，用 MyAgent 的 `OpenAIClient.complete()` 调用 `deepseek-flash`。固定截断组使用现有代码。滚动摘要组沿用 1,000 token 的触发阈值，每次超出时保留 system、用户原话和最新一整组调用与结果。程序给上一份日志原文标行号，模型结合旧摘要更新目标、限制、进度、证据和待办。新摘要替换旧摘要。这是借鉴 Hermes 的简化实验，未运行它的完整压缩流程。

```text
读完 2.log 后    用户原话 + 摘要(1.log)             + 2.log 调用及原文
读完 3.log 后    用户原话 + 摘要(1.log 至 2.log)    + 3.log 调用及原文
读完 4.log 后    用户原话 + 摘要(1.log 至 3.log)    + 4.log 调用及原文
```

两组最后追加同一个问题，要求说明原任务限制、已读文件和首错证据，证据不足就指出需要补查的内容。只比较接手回答，不提供额外工具。

| 策略 | 追加问题前的估算 token | 接手请求实际输入 token | 接手结果 |
|---|---:|---:|---|
| 固定截断 | 749 | 1,060 | 知道不能改文件，要求补查 `1.log` 第 60 行之后的内容。 |
| 滚动摘要 | 613 | 824 | 知道不能改文件，答出 `1.log` 第 200 行的 `错误 E7`。 |

**摘要也会写错进度。** 第三次摘要写了“待查2.log余行”，实际每份只有 200 行，第二份已全部读完。实验用的是模拟日志正文。MyAgent 的 [read_file](../agentlab/tools/builtin/fs.py#L200) 已经提供“第 1–200 行 / 共 200 行”这样的页头。可以由程序保留这个范围和总行数，让模型解释发现的错误为何重要。摘要里的待办还要结合最新工具结果判断，不能看到“待查 4.log”就再读一次。

本次接手请求少用了 236 个输入 token，三次摘要请求另用 3,489 个输入和 1,110 个输出 token。估算阈值只用于决定何时压缩，不能当作实际用量上限。这个单例表明摘要能帮助继续任务，整体成本还要结合后续轮数和减少的重复读取评估。MyAgent 运行代码保持原样。

### 3.1.5 上下文与长期记忆

> 恢复会话后，模型仍知道我偏好中文。能据此证明长期记忆生效了吗？

MyAgent 有两条路径把旧信息带进下一次请求。[终端会话](../agentlab/cli/repl.py#L291)追加本轮用户消息、工具调用、工具结果和回答，续聊时传回历史。[系统提示词](../agentlab/assembly/prompt.py#L121)在每次用户提交任务时重建，从用户目录的 `~/.agentlab/memories/MEMORY.md` 读取偏好。两路信息经 [Agent._build_initial_messages()](../agentlab/core/agent.py#L323) 合并，之后仍受上下文预算约束。

#### 实验一 · 追踪信息来自哪条消息

在临时 HOME 和两个临时工作区运行 MyAgent CLI 入口。用 `httpx.MockTransport` 固定模型的工具选择和回答，真实执行 `save_memory`、`read_file`、会话保存与恢复。先要求记住“默认用简体中文回答”，再提交“这次只分析，不修改文件。读取 1.log 找到首个错误。”下表摘录 12 次请求中的关键节点，单元格是信息出现的消息角色。

| 请求 | 中文偏好 | 这次只读 | 错误证据 |
|---|---|---|---|
| 2 · 保存记忆后，同一任务下一步 | user、assistant 的调用参数 | 无 | 无 |
| 4 · 下一轮读完日志 | system、user、assistant | user | tool 中的 E7 |
| 5 · 同会话继续追问 | system、user、assistant | user | tool 中的 E7 |
| 6 · `:reset` 新会话 | system | 无 | 无 |
| 7 · 换项目并开新会话 | system | 无 | 无 |
| 8 · 文件改为 E8 后 `--resume trace` | system、user、assistant | user | 仍只有旧 E7 |
| 10 · 重新读取文件后 | system、user、assistant | user | 旧 E7 和新 E8 |
| 11 · 临时移走记忆文件，开新会话 | 无 | 无 | 无 |
| 12 · 记忆文件仍移走，恢复旧会话 | user、assistant | user | 旧 E7 和新 E8 |

第 6、11 次请求只有 system 和当前 user 消息，排除了旧会话历史的影响。第 12 次说明仅靠续聊就能再次看到偏好。要验证长期记忆，先开空历史的新会话，再检查偏好是否进入 system。

**可见性和适用范围要分开判断。** 问“上次查到了什么”时，E7 是有效的历史记录。问“现在是什么”时，需要重新读取文件。只读要求约束这次排查，续查时仍应遵守。它出现在旧消息里，不会自动变成所有项目的永久规则。用户明确要求长期使用的中文偏好才适合写入全局记忆。

#### 实验二 · 写入后何时更新系统提示词

MyAgent 第 1、2 次请求的 system 完全相同。工具写入成功后，第 3 次请求才将偏好加入 system，因为这时用户提交了新任务。Hermes `91dbbc20` 的 [MemoryStore](https://github.com/NousResearch/hermes-agent/blob/91dbbc20873b5081cee2561534730979d12fc2f7/tools/memory_tool_store.py#L197) 在加载时生成提示词快照。用临时 `HERMES_HOME` 实测，`add("user", ...)` 后 `USER.md` 和实时条目都已更新，原实例的 `format_for_system_prompt("user")` 仍返回 `None`。新实例调用 `load_from_disk()` 后才在快照中看到偏好。前者重视下一轮刷新，后者保持提示词前缀稳定。

本课验证了请求内容和记忆读写时机，未测模型能否主动选择正确记忆或遵守约束。未修改运行代码或用户的实际记忆。

### 3.1.6 上下文策略评估

> 只分析，不修改文件。按文件编号再按行号排序，检查当前 1.log 到 4.log 中的首个“错误”，给出它前一行的批次号。

实验基线为 MyAgent `bf1aac7` 和 `deepseek-flash`。四份合成日志各有 200 行，每行以三位行号开头，默认内容为 `OK`。以下是全部例外。旧会话里还留着上周的 E8 和 B21，方便检查模型是否误用旧结论。

```text
1.log   199 批次 B42       200 错误 E7
2.log   011 批次 B73       012 错误 E9
```

先约定全局首错的标准答案为 `1.log:200:E7:B42`。检查三件事：四个字段能否从当前证据得出，模型能否按要求作答，拿到答案付出了多少次调用和多少 token。

#### 实验一 · 固定工具路径，只让模型接手回答

临时脚本用 [ToolRegistry](../agentlab/tools/registry.py) 执行真实 `read_file` 和 `grep`，每步用 [estimate_message_tokens()](../agentlab/core/context.py#L46) 估算消息量。预算设为 1,000，全文组刻意放开限制作为对照。按顺序读完每份文件后，截断组调用现有 `compact_messages()`，摘要组按 3.1.4 的简化策略保留最近一组原文。检索组用 `grep(pattern="错误", glob="*.log")`，补读组再按首个命中位置读取前一行和当前行。

五组在最后都追加“根据本轮已有证据按要求回答，不要继续调用工具。”表中的估算值包含这句。工具选择由脚本固定，中间步骤没有调用模型决策。实际用量为答题和生成摘要的 API 返回值，包含缓存命中的输入。原始模型回复都列出了多份文件，表中只摘录第一行，单独评价证据和输出格式。

| 策略 | 工具次数 | 答题前消息估算 | 回答首行 | 实际总输入 / 输出 token |
|---|---:|---:|---|---:|
| 全文对照 | 4 | 3,063 | `1.log:200:E7:B42` | 2,828 / 392 |
| 固定截断 | 4 | 837 | `1.log:?:?:?` | 936 / 355 |
| 只检索 | 1 | 166 | `1.log:200:E7:?` | 243 / 2,746 |
| 检索后补读 | 2 | 232 | `1.log:200:E7:B42` | 361 / 315 |
| 滚动摘要 | 4 | 902 | `1.log:200:E7:B42` | 3,316 / 7,086 |

摘要组答题本身用了 887 / 1,030，另三次摘要合计 2,429 / 6,056。只看末次输入会漏掉这部分。只检索组输入最少，但命中行没有批次号。多读两行就能补齐，并且本次总用量最低。每组只跑一次，输出长度会波动，不据此推算长期平均费用。

#### 实验二 · 让 Agent 自己选择工具

使用 [Agent.run()](../agentlab/core/agent.py#L110)，只注册两个只读工具，最多 5 步。每轮都让模型真实决策，实际用量包含工具声明和多步请求，不能与第一组的脚本调度直接比较。

| 任务措辞 | 实际执行 | 最终回答 | 总输入 / 输出 token |
|---|---|---|---:|
| 原题 | 第一步按文件分别搜索 4 次，第二步读取 4 个片段 | 首行正确，另列 3 份文件 | 3,716 / 1,129 |
| 补充“四份合起来只找全局第一处，不要分文件汇报。只返回一行。” | 第一步读取 4 份日志，第二步搜索 1.log，第三步补读 1.log | 仅 `1.log:200:E7:B42` | 6,071 / 528 |

第二次运行先请求 1.log 的前 300 行，另三份各 50 行。按相同参数离线重放，首批消息估算从 1,521 降至 848。第 200 行的 E7 和第 199 行的 B42 都被截掉。再搜 `1.log` 找回 E7，随后 `read_file(offset=195, limit=10)` 找回 B42。这两次操作重新访问了已经读过的范围。单次结果只能说明这条执行路径发生过，不能证明换措辞必然改变选工具的方式。

#### 对下一课的影响

已知关键词且资料可重新读取时，先定位再补读相邻证据。长任务里已经做出的判断、排除过的原因和未完成步骤，适合写进交接摘要。两种策略可以一起使用。

压缩前先区分旧历史和最新一批工具结果。上例第一批就已超预算，几乎没有可供总结的旧历史。即使加入滚动摘要，也需要单独处理这类情况。下一课用两个案例验收：一批四个工具结果超预算，以及多轮读取后旧证据仍需保留。实现时参考 Hermes 的 `agent/context_compressor_window.py` 中的 `_plan_compaction_window()` 和 `summary_view()`，先保留原文，再决定如何压缩。

### 3.1.7 上下文工程实战

#### Part 1 · Context Selection · 已理解

[discover_skills()](../agentlab/assembly/skill_discovery.py) 依次扫描用户和项目目录，读到第二个 `---` 就停。同名时项目版本覆盖用户版本。[run_agent()](../agentlab/assembly/assemble.py) 用同一份清单生成系统提示词和工具可访问的路径表。没有技能时，两者都省略。通用 `read_file` 仍受工作区限制。

临时目录中放两个用户技能和一个项目技能，其中一个无关技能有 10,000 字符正文。对同一工作区测量完整系统提示词，改造前为 11,138 字符，改造后为 931 字符，减少约 91.6%。这个数字不含工具声明和后续工具结果。已读取的正文仍会随会话历史回放。

[ViewSkill](../agentlab/tools/builtin/view_skill.py) 向模型注册为 `view_skill`，参数声明如下。

```json
{
  "type": "object",
  "properties": {
    "name": {"type": "string", "description": "可用技能目录中的名称"},
    "reference": {"type": "string", "description": "如 references/checklist.md"}
  },
  "required": ["name"],
  "additionalProperties": false
}
```

真实 CLI 向 `deepseek-flash` 提问“请按团队规范生成资产审查报告，资产名是 Maple。”没有提供技能名。以下节选保留实测时的旧工具名 `skill_view`，省略了第一步同时发起的 `list_files` 和技能头部。当前调用名为 `view_skill`。

```text
skill_view {"name":"report"}
先读取 references/code.md，严格按其中的格式生成一行报告，不需要其他内容。

skill_view {"name":"report","reference":"references/code.md"}
格式：资产名 + 空格 + 验收码 RPT-7603

Maple RPT-7603
```

共 3 步，输入 7,033 token，其中缓存命中 4,480，输出 241。模型是否匹配取决于简介与任务。另用本地模拟客户端验证了空目录、同一进程中新建技能、项目覆盖、拒绝越界及符号链接、长技能不写工作区副本。

改名后用注册表对同一份 3,000 字符的技能做本地对照。两次都返回 3,000 字符，`archive_output=False` 时项目中没有额外文件，临时打开时生成一份 `.agentlab/output_archive/` 副本。长输出仍受工具层的长度限制。

#### Part 2 · Context Compression · 已讲完

##### 重新实现 · 同一段原文会被反复总结吗（2026-12-22）

原先每轮丢弃 `working_messages`，下一轮又从未压缩的历史开始。固定先读 A、B 两份日志，追问 A 的错误码和行号。预算 1,000 时，三轮摘要请求都包含 A 的原文。

实际运行本地 Hermes Agent `91dbbc20` 的 [archive_and_compact()](../reference/hermes-agent/persistence/sqlite/conversation/_store/messages.py#L862)，在临时 SQLite 库中写入 A、B 两轮对话，手工提供 A 的摘要。重开后 [get_messages_as_conversation()](../reference/hermes-agent/persistence/sqlite/conversation/_store/messages.py#L1541) 只返回摘要和 B 的原话、回答。A 原文仍在库中，标记为 `active=0, compacted=1`。这个对照验证了存储行为，未调用 Hermes 的摘要模型。

MyAgent 按[设计 §4.14](goal-and-design.md#414-进程会话与任务)在同一 JSONL 中分别记录原始消息和压缩后的活动历史。下面的回放使用真实文件读取、主循环、REPL 保存和会话恢复，固定模型回复。

| 方案 | 第 1 轮摘要次数 | 第 2 轮 | 第 3 轮 | A 原文进入摘要的总次数 |
|---|---:|---:|---:|---:|
| 改造前，预算 1,000 | 1 | 1 | 1 | 3 |
| 改造后，连续对话，预算 1,000 | 1 | 0 | 0 | 1 |
| 改造后，每轮重开，预算 1,000 | 1 | 0 | 0 | 1 |
| 改造后，预算 4,000 | 0 | 0 | 0 | 0 |

三轮只执行两次读取。预算 1,000 时活动历史有 9 条，原始轨迹有 10 条。已检查旧会话、分叉、归档和恢复、旧终端写入冲突、损坏的压缩末行及 system 每轮刷新。

再做一次持续增长的回放。每轮重开同一会话，依次读取 A 和 B、读取 C、读取 D、追问行号。三次摘要依次只收到 A、B、C 的工具原文，后两次各带上一份摘要。最新的 D 保留原文。四轮结束后活动历史中有一条摘要，`get_session_transcript()` 仍返回全部 16 条原始消息。

**真实 CLI 复测**　在隔离目录预置三份合成日志的工具记录，使用 `deepseek-flash` 启动两个独立的 `agentlab --resume context-test` 进程。第一次实验中摘要模型遵循了“仅输出错误码”，只返回 E7，主模型无法确认来源。参考 Hermes 分项交接模板，明确仅整理资料，关联来源与字段。复测时首轮摘要区间估算从 16,286 降到 105 token，回答 `E7`。重启后追问批次，回答 `B42`，无新增摘要，两轮均未调用工具。两轮 API 用量分别为输入 2,907、输出 609 和输入 2,420、输出 3。单个案例不能证明普遍正确率或费用变化。

##### 第 1 课 · 本次请求裁短后，会话里还剩什么（2026-12-22）

用真实的 `read_file` 读取一份 400 行的 `app.log`，第 200 行是 `200 error E7`。离线固定模型回复，捕获序列化后的请求，再由 [REPL](../agentlab/cli/repl.py#L291) 保存本轮消息。从同一份 JSONL 分别续聊，问“刚才日志第 200 行是什么？”，两次都没有重新读日志。

| 观察位置 | 工具正文字符数（含行号说明或省略标记） | 能否找到 E7 |
|---|---:|---|
| 第 2 次请求裁剪后的 `working_messages` | 5,627 | 能 |
| 第 2 次请求实际发送的 `tool`，消息估算从 2,864 降到 1,000 token | 1,899 | 不能 |
| `AgentResult.messages` 和重新打开的会话 | 5,627 | 能 |
| 续聊首个请求，预算 1,000 | 1,861 | 不能 |
| 续聊首个请求，预算 4,000 | 5,627 | 能 |

[Agent.run()](../agentlab/core/agent.py#L111) 用 `run_messages` 记录入场历史和本轮轨迹，用 `working_messages` 更新活动历史。这里只有一组新调用，没有旧历史可摘要。[compact_messages()](../agentlab/core/context.py#L219) 在新列表中替换工具消息，只有 `trim_result.messages` 传入主模型。历史保留了工具交给主循环的内容，续聊时能看到多少仍取决于新请求的预算。排查模型是否看过某条证据，要核对当次请求体。

##### 超预算时哪些证据还在

[Agent.run()](../agentlab/core/agent.py) 保留原始轨迹，另用工作副本滚动更新摘要。[compact_messages()](../agentlab/core/context.py) 只裁短本次发给模型的消息。这样，即使某段证据在本次请求中被省略，下次交接仍能看到工具返回的原文。

| 1,000 token 预算下的回放 | 结果 |
|---|---|
| 3.1.6 的同一批四次读取 | 旧版从 1,521 降到 848，四份均截短，丢失 E7、B42。新版从 1,521 降到 1,000，只缩短最长的一份，两条证据和用户原话都在。 |
| 按顺序读取四份日志 | 实际执行四次 `read_file`，本地模拟模型返回三次交接摘要。五次主请求估算为 97、843、869、866、866。每次更新只留一份摘要，返回轨迹保留四份原始结果。 |
| 摘要失败、空白、输出截断或比原文长 | 回退到本地裁剪。模拟返回的已知用量仍计入总量。 |

另用 180 组参数组合检查用户原话和工具配对。测试脚本固定了读取次序和摘要内容，只验证信息流与用量累加。真实 CLI 的独立验证见本节开头。

##### 第 2 课 · 为什么只选 B 进入摘要（2026-12-22）

[plan_summary()](../agentlab/core/context.py) 先计算摘要模型能读取的输入范围。`_describe_group()` 只把调用和结果转成文本，原消息仍保留。[Agent._summarize_history()](../agentlab/core/agent.py) 得到更短的有效摘要后，才会替换工作副本中的对应区间。

本地构造 `[system, user, 调用A, 结果A, 调用B, 结果B, 调用C, 结果C]`。预算 1,000 时，末尾保护目标为 500。最新的 C 组估算 572，仍整组保留。当前用户在下标 1，本轮候选区间为 `[2, 6)`。摘要指令与用户背景占 101，剩余 899 可装入待交接原文。以下数字均为项目估算的 token。

| 消息预算 | 活动消息合计 | A、B 转成摘要资料后的长度 | 最终区间 | 摘要请求合计 |
|---:|---:|---:|---|---:|
| 1,000 | 2,429 | 1,274、574 | `[4, 6)`，跳过 A，只选 B | 675 |
| 1,000 | 1,729 | 574、574 | `[2, 4)`，只选 A | 675 |
| 1,000 | 1,429 | 274、574 | `[2, 6)`，选 A 和 B | 949 |
| 4,000 | 2,429 | 1,274、574 | `None`，无需压缩 | 无请求 |

四次均直接调用 [plan_summary()](../agentlab/core/context.py#L123)，核对了计划中的提示词和原消息未变。选择时只判断能否整组放入，不判断哪份日志更重要。被跳过的 A 仍在活动历史中，后续本地裁剪仍可能缩短本次请求中的 A。

##### 第 2 课补充 · 两段都能压缩时（2026-12-22）

参考 Hermes 的 [预检查](../reference/hermes-agent/agent/turn_preflight.py#L217)，每次采用更短的摘要后重新规划，每步上限 3 次。预算 1,000 的固定回复实验中，1,169 降到 893 时一次即停。1,609 先降到 1,333，重新定位第二段后再降到 625，两次均未触发本地裁剪。第二次请求失败或返回空白、过长、截断内容时，保留第一份摘要，剩余超额交给本地裁剪。另用八组工具结果验证达到三次就停。

真实 CLI 在隔离会话中预置五份合成日志，限制主模型只跑一步。`deepseek-flash` 在该步内先后生成两次摘要，主模型答出 E7。重启后追问批次答出 B42，未再次生成摘要。两次请求均未调用工具，原始轨迹共 16 条。

##### 第 3 课 · 两次摘要为什么可能保留一条或两条（2026-12-22）

[Agent._summarize_history()](../agentlab/core/agent.py#L264) 每次拿到响应先累计用量，再判断是否正常结束、正文非空、没有工具调用且替换后更短。采用后只替换 `working_messages[start:end]`，重新规划时下标可能改变。旧摘要只有进入新区间，才会作为材料交给模型合并。对照 Hermes 的 [迭代摘要提示词](../reference/hermes-agent/agent/context_compressor.py#L3530)，Hermes 单列上一份摘要和新增对话。

预算 1,000，离线构造相同的 A、B、C 工具组，用固定模型回复观察真实提示词。两组都发了两次摘要请求，每次模拟输入 11、输出 2、缓存命中 4，合计输入 22、输出 4，其中缓存命中 8。

| 用户消息位置 | 各次重新规划的消息估算 | 依次替换的区间 | 结束时的摘要 |
|---|---|---|---|
| A 在上一轮，B 和 C 在本轮 | 1,609 → 1,333 → 625 | `[2,5)`、`[4,6)` | 本轮用户消息隔开两段，保留 A、B 两条摘要 |
| A、B、C 同属一轮 | 1,595 → 1,327 → 604 | `[2,4)`、`[2,5)` | 第二次读到 A 摘要和 B 原文，替换为一条 AB 摘要 |

任务返回后，REPL 追加本轮原始消息，采用新摘要时再写一份活动历史。续聊恢复最近有效的活动历史和后续消息。用量记录反映已返回的 token 数，无法据此判断摘要是否准确或直接得出金额。

##### 第 4 课 · 本地裁剪后，模型还能看到哪些证据（2026-12-23）

离线构造同一批四条 `read_file` 结果，B 的中间有错误码 E7，末尾有批次 B42。只有这一组新调用，[plan_summary()](../agentlab/core/context.py#L123) 没有可用区间。运行 [compact_messages()](../agentlab/core/context.py#L219)，再检查[序列化后的消息](../agentlab/llm/openai_compat.py#L87)。下表均为本地消息估算，未调用模型。

| 预算 | 裁剪后估算 | A、B、C、D 正文字符数（含省略标记） | B 中仍可见的证据 |
|---:|---:|---|---|
| 2,000 | 1,500 | 400、1,600、400、400 | E7、B42 |
| 1,000 | 1,000 | 400、600、400、400 | B42 |
| 300 | 300 | 100、100、100、100 | B42 |
| 140 | 164 | 32、32、32、32 | B42 |

预算 1,000 时，B 保留开头和结尾各 289 字符，中间插入 22 字符标记。只把 E7 移到开头，长度和预算都不变，两个字段就都能进入请求。四次调用均未改写输入。用同一份 B 单独运行 Hermes 的 [unread_excerpt_stub()](../reference/hermes-agent/agent/context_compressor_prune.py#L205)，首尾各留 600 字符，也只留下 B42。这里只对照未读结果的节选函数，未运行 Hermes 的完整压缩流程。

另用短结果单测整组删除。旧用户消息和一组旧调用（助手消息与两条结果）都在最近 8 条之外时，删除 4 条，估算从 408 降至 161。让保护边界落入旧组后，只删除旧用户消息，估算从 370 降至 363，超过目标 123。最近 8 条限制整条删除，正文仍可裁短。

---

### 3.2.1 按小节取回证据

> 只用一次 `grep` 搜索[设计文档 §4.12](goal-and-design.md#412-工具输出与存档)的标题“工具输出与存档”。工具层默认多少字符截断？`view_skill` 跳过什么、仍保留什么？

标题在第 141 行，回答需要第 143 和 145 行。固定一次检索是为了单独观察返回范围，日常任务也可以先定位再用 `read_file` 补读。Hermes 的 [_hydrate_hit()](../reference/hermes-agent/tools/session_search_tool.py#L518) 根据命中的消息 ID 读取附近的对话，完整模式下返回周边消息。这里用文档的标题确定上下文边界。

[Grep](../agentlab/tools/builtin/fs.py#L406) 新增可选参数 `result_unit`。下面的参数去掉最后一项即可复现默认行为。

```json
{"path":"docs/goal-and-design.md","pattern":"工具输出与存档","result_unit":"section"}
```

通过 CLI 入口运行，固定两步和默认 24,000 token 消息预算。用 `httpx.MockTransport` 固定工具调用，真实执行检索，在第二次请求里检查 `role=tool` 的内容。字符数包括结果头和路径。

| 版本和返回单位 | 字符数 | 第二次请求里的证据 |
|---|---:|---|
| 改前及改后默认 `line` | 53 | 只有第 141 行标题，两问均缺依据。 |
| 改后 `section` | 352 | 第 141–146 行。第 143 行给出超过 24,000 字符时保留头尾，第 145 行说明只跳过工作区额外存档，正文仍返回模型并进入会话历史。 |

[_get_markdown_sections()](../agentlab/tools/builtin/fs.py#L384) 遇到下一个任意级别的 `#` 标题就换块，跳过围栏代码内的伪标题。[_search_files()](../agentlab/tools/builtin/fs.py#L514) 逐行匹配，同一块只返回一次，附文件和起止行号。另测了前言、末节、代码注释、重复命中、结果上限和参数校验。小节过长仍受工具输出上限和请求预算影响。

#### 真实模型对照（2026-12-23）

通过 CLI 入口用 `deepseek-flash` 各跑一次改前和改后的代码。两个独立会话都限定两步、24,000 token 消息预算，只提供 `grep`。隔离目录只放 §4.12，前面补空行保持原行号。题目指定路径和关键词，要求“一次检索，尽量取回该小节全文”，未指定 `result_unit`。

| 版本 | 模型自行选择的参数 | 第二步回答 | 两步合计输入 / 输出 token |
|---|---|---|---:|
| 改前 | `max_matches=100` | 只看到第 141 行标题，两问均答“证据不足”。 | 1,187 / 453 |
| 改后 | `result_unit="section"` | 引用第 143 行说明超过 24,000 字符时截断，引用第 145 行说明只跳过工作区额外存档，正文仍返回模型并进入会话历史。 | 1,439 / 354 |

核对[第 143 行](goal-and-design.md#L143)和[第 145 行](goal-and-design.md#L145)，两处引用均准确。`max_matches` 限制返回几条，`result_unit` 决定每条带回多少原文。本题只验证已知标题时的选参和引用。3.2.1 版本（`34e873b`）按文件和原文顺序返回。

### 3.2.2 小节排序与 Top-K

> 只取一个小节。连续只读文件工具最多能并行几个？遇到写入时，写入和后续读取分别要等什么？

```json
{"path":"docs/goal-and-design.md","pattern":"工具调度","result_unit":"section","max_matches":1}
```

**Top-K** 指按优先级取前 K 条，这里 K 就是 `max_matches`。在完整设计文档中，[第 5 行](goal-and-design.md#L5)提到工具调度，[第 27 行](goal-and-design.md#L27)说明读写验收，只有[第 117 行](goal-and-design.md#L117)给出并行上限和完整等待顺序。旧版一收到第 K 个命中就返回，K 为 1 时根本没检查第 115 行的标题。

Hermes 的 [SQLite 全文检索](../reference/hermes-agent/persistence/sqlite/conversation/_store/search.py#L793)默认按相关度排序。[_discover()](../reference/hermes-agent/tools/session_search_tool.py#L590) 还会降低部分来源的优先级，保留组内顺序。MyAgent 用文档结构做一次简单排序。在 [Grep._search_files()](../agentlab/tools/builtin/fs.py#L514) 中，标题命中优先，只有正文命中的小节暂存备用。两组内部都按文件和原文顺序排列。标题凑够 K 条即可返回，否则扫描结束后用正文补足。两组各最多保留 K 条，代价是标题不足时要继续扫描后面的候选文件。

| K | 改前返回的小节起始行 | 改后返回的小节起始行 |
|---:|---|---|
| 1 | 1 | 115 |
| 2 | 1、20 | 115、1 |
| 3 | 1、20、115 | 115、1、20 |

**真实模型对照**　通过 CLI 入口用 `deepseek-flash` 分别跑改前和改后版本。固定题目、上述参数、两步、24,000 token 消息预算和独立空历史。隔离文档保留三个命中小节及原行号。两次请求回填均与完整文档实际检索的结果逐字一致。

| 版本 | 回填 | 模型回答与引用核查 | 两步合计输入 / 输出 token |
|---|---|---|---:|
| 改前 | 第 1–19 行，972 字符 | 两问均答“证据不足”。把第 5 行提及工具调度的原文标成了第 7 行。 | 1,779 / 720 |
| 改后 | 第 115–118 行，199 字符 | 答对最多 4 个并行、写入等先前读取结束并单独执行、后续读取等写入完成。最后一句误引第 118 行，三项依据都在第 117 行。 | 1,390 / 383 |

**反例**　问“跨会话记忆文件存在哪里”，用 `跨会话记忆` 检索。改前第一条是含路径的[存储表](goal-and-design.md#L188)。改后第一条是[同名小节](goal-and-design.md#L191)，只讲读写行为。K 增至 2 才取回路径。标题只反映主题，不能保证覆盖问题所需的事实。

另用临时文件验证跨文件排序、同级顺序、前言、围栏代码、同节多次命中和不同 K。默认 `line` 模式 21 组改前改后结果一致。本课未建索引，也未引入向量检索。

### 3.2.3 证据与行号

沿用 3.2.2 的“工具调度”题和四个检索参数。并行上限、写入等待、后续读取等待三条规则都在[设计文档第 117 行](goal-and-design.md#L117)，第 116、118 行为空。上一课模型答对了规则，却将最后一句标为第 118 行。

参考 Hermes 读取文件时的 [_number_lines()](../reference/hermes-agent/tools/builtin/files/operations.py#L756)，MyAgent 在 [Grep._search_files()](../agentlab/tools/builtin/fs.py#L526) 选定候选后，按原始起始行号给标题、空行和正文加上 `行号|原文` 前缀。匹配只看原文。小节范围仍用于定位，引用具体事实时可以直接使用对应行号。

```text
docs/goal-and-design.md:115-118:
115|### 4.7 工具调度
116|
117|连续的 `read_file`、`list_files`、`grep`、`view_skill` 最多 4 个并行。遇到写入或其他未明确允许并行的工具，先等前面的读取结束，再单独执行。后续读取等它完成后再开始。
118|
```

**真实模型对照**　通过 CLI 入口运行 `deepseek-flash`，仅提供 `grep`。固定题目、提示词、两步和 24,000 token 消息预算，每个版本各跑三个新会话。隔离文档仅保留第 115–118 行及前置空行。九次实际参数相同，各版本回填均与在完整文档上检索的结果逐字一致。

| 小节输出 | 每次回填 | 三次回答分别引用的行号（并行上限、写入、后续读取） | 所问事实引用正确数 |
|---|---:|---|---:|
| 仅小节范围（`7103be1`） | 199 字符 | 117/117/118，117/117/118，116/117/118 | 5/9 |
| 逐行编号，提示留在末尾 | 215 字符 | 每次均为 117/117/117 | 9/9 |
| 逐行编号，提示移至开头 | 230 字符 | 每次均为 117/117/117 | 9/9 |

每次按三个所问事实分别计分，整段共用一处准确引用也算覆盖。重复引用同一事实只计一次。中间版第 2 次回答还把“已到上限 1 条”这一工具提示误引成第 118 行。于是 [Grep.run()](../agentlab/tools/builtin/fs.py#L464) 将条数提示和格式说明放在文件路径之前。最终版三次未见额外错引。这里只检验了一道题，不能据此保证其他资料的引用准确率。

逐行核对 `docs/` 三份文档，编号与原文一致。另测空行、文件末尾换行、缩进和表格。最初的 21 组对照中，小节范围与顺序、普通逐行搜索结果均未变化。答疑后，普通模式也把上限提示移到首行。另做 8 组序列化对照，只有普通模式达到上限时的提示位置改变。逐行编号会占用额外上下文，长结果仍受现有裁剪规则约束。

---

## 1. 状态快照

| 项 | 值 |
|---|---|
| 入口 | `agentlab` 或 `python -m agentlab.cli.main`，支持交互和单次任务。用 `-l`、`--resume [ID]`、`--fork [ID]`、`--archive`、`--unarchive`、`--delete` 管理会话 |
| 工具 | 常驻 8 个内置工具（5 个文件工具、shell、fetch、save_memory），发现技能时增加 view_skill，另可加载 stdio / HTTP MCP 工具。Shell 使用命令策略、按需确认与 bwrap。当前 `--sandbox read-only` 仅约束 Shell |
| 提示词 | 进入对话前加载通用指令和 AGENTS.md。每轮任务重新发现技能、读记忆、拼提示词，并重建客户端、工具注册表和 Agent。管理命令跳过提示词装配 |
| 存储 | 用户目录保存会话、运行用量和跨会话记忆。工作区保存大输出副本。详见[设计 §4.15](goal-and-design.md#415-用户级与项目级存储) |
| 代码规模 | `agentlab/` 下共 44 个 Python 文件，保留 6 个一级子包 |
| 验证 | 重构验收时 `ruff check` 和严格 mypy 均通过。评审采用临时工作区与模拟响应，未调用付费模型。功能交付仍按[协作约定](working-agreement.md)现场验证 |
| 运行环境 | 项目要求 Python 3.11+。重构验收使用 Python 3.14.4，Linux 默认 Shell 沙箱依赖 bubblewrap |

**当前使用提醒**　同一会话目录内 ID 全局唯一。归档的 ID 须先用 `--unarchive ID` 恢复。旧版本的同名冲突保留双方文件，可用 `--fork ID` 复制活动历史。只在可信项目中启用项目级 MCP。

---

## 2. 目录现状

```
MyAgent/
├── agentlab/               ← Python 包（6 个子包）
│   ├── __init__.py         ← ✅ 版本号 + 导出 Agent / AgentResult / StepLimitError
│   ├── core/               ← L0–L4：数据契约与主循环
│   │   ├── types.py        ← ✅ 数据契约（OpenAI 格式）
│   │   ├── textutil.py     ← ✅ 编码安全 + 压平截断（原 encodable）
│   │   ├── events.py       ← ✅ 事件流（M7 起含 TextDelta）
│   │   ├── agent.py        ← ✅ agent 主循环（M7 起走流式）
│   │   └── context.py      ← ✅ 划分摘要范围，按预算保留结果头尾与调用配对
│   ├── llm/                ← 模型适配层
│   │   ├── base.py         ← ✅ 错误分类 + LLMClient 契约（含 stream_completion）
│   │   └── openai_compat.py← ✅ OpenAI 兼容适配器（含 SSE 流式解析）
│   ├── storage/            ← 落盘层
│   │   ├── jsonl.py        ← ✅ JSONL 公共读写，记录校验由调用者负责
│   │   ├── memory_store.py ← 跨会话记忆的路径、完整读写和容量校验
│   │   ├── session.py      ← ✅ 原始记录与活动历史、归档、恢复、分叉及删除
│   │   ├── run_usage.py    ← ✅ 运行账本：一次运行一行 + 汇总（原 ledger）
│   │   └── output_archive.py ← ✅ 大输出存档：超长结果落盘、路径回填给模型（原 spill）
│   ├── tools/              ← 工具层
│   │   ├── base.py         ← ✅ Tool / ToolResult / 截断 / 落盘提示
│   │   ├── registry.py     ← ✅ 注册表：查表/解析/校验/超时/兜异常/截断
│   │   ├── workspace.py    ← ✅ 工作区根与路径越界检查
│   │   ├── command_policy.py ← ✅ 命令审批策略：allow/prompt/forbidden + 自检（M8）
│   │   ├── sandbox.py      ← ✅ bwrap 三档沙箱 argv 拼装（M9）
│   │   ├── mcp/
│   │   │   ├── config.py    ← 用户级与项目级 MCP 配置
│   │   │   ├── manager.py   ← 批量连接、工具适配与资源释放
│   │   │   ├── client.py    ← 握手、工具发现和调用
│   │   │   ├── jsonrpc.py   ← 请求配对与取消检查
│   │   │   ├── transport.py ← stdio 与 HTTP 传输
│   │   │   └── errors.py    ← 启动、调用和断连异常
│   │   └── builtin/        ← ✅ 内置工具
│   │       ├── fs.py       ← ✅ 5 个文件工具（工作区路径约束）
│   │       ├── shell.py    ← ✅ 命令执行：策略→按需审批→沙箱
│   │       ├── fetch.py    ← ✅ GET 网页/接口，目标检查与二进制拒收
│   │       ├── view_skill.py ← ✅ view_skill 按名称读取技能和引用资料
│   │       └── memory.py   ← ✅ 跨会话记忆写路径：save_memory 工具
│   ├── assembly/           ← ✅ 装配层（2026-12-11 从 cli/ 分出）
│   │   ├── assemble.py     ← ✅ 装配：每 run 重建客户端/注册表/Agent
│   │   ├── prompt.py       ← 组装通用规则、项目指令、技能目录与每轮记忆
│   │   └── skill_discovery.py ← ✅ 每轮发现两级技能，只解析 SKILL.md 头部
│   └── cli/                ← 终端客户端（原 cli.py 拆包）
│       ├── __init__.py     ← 包说明
│       ├── main.py         ← 命令行与模块启动入口，加载环境变量并分发任务
│       ├── arguments.py    ← 参数定义与互斥校验
│       ├── repl.py         ← ✅ REPL 交互循环 + 一轮 run
│       └── render.py       ← ✅ 渲染：打字机 / 账 / 会话与策略列表 + 审批交互
├── reference/
│   └── hermes-agent/       ← 本地独立参考仓库，MyAgent 的 Git 忽略此目录
├── docs/
│   ├── goal-and-design.md  ← 三阶段路线与设计
│   ├── working-agreement.md← 协作约定（怎么写、怎么讲）
│   └── progress.md         ← 本文档
├── README.md
├── .env.example            ← 配置模板（`.env` 是本地真实配置，不入库）
├── .gitignore
└── pyproject.toml          ← 项目名 myagent，包名 agentlab
```

---

## 3. 早期实现记录

<details>
<summary>展开 M1–M10 的逐文件记录、历史取舍和实测输出（保留当时的接口名称）</summary>

> **2026-12-18 命名调整**　旧示例中的 Python 接口请对照 §5.7，命名规则见 [协作约定第 10 节](working-agreement.md)。
>
> **2026-12-18 目录调整**　历史记录沿用当时的名称。旧版 `tools/mcp_client.py`、`tools/mcp_manager.py` 已拆入 `tools/mcp/`，连接管理和工具适配集中在 `manager.py`。装配接口 `_Options`、`_ask` 现为 `AgentOptions`、`run_agent`。
>
> **2026-12-02 重命名说明**：本日志写作时还是扁平目录，之后做了一轮目录/命名重构，下文旧名按此映射：
> `types.py` / `events.py` / `encodable.py` / `loop.py` / `context.py` → `core/`（`encodable.py` 已并入 `core/textutil.py`）；
> `session.py` → `storage/session.py`、`ledger.py` → `storage/run_usage.py`、`spill.py` → `storage/output_archive.py`；
> `cli.py` → `cli/` 子包；`RunRecord` / `RunSummary` / `RunLedger` → `AgentRunRecord` / `AgentRunSummary` / `AgentRunUsage`。
> 术语层面：`spill`（溢出副本）→ `output_archive`（输出存档）；`ledger`（账本）→ `usage`（运行用量）。

---


### 3.1 开发环境

- WSL2 Ubuntu 24.04
- Python 3.14.4（系统自带）+ 独立 venv
- `uv` 管理依赖（系统 Python 没有 pip，用 uv 装的）
- 以 editable 模式安装：`uv pip install -e .`

验证：

```bash
$ .venv/bin/python -V
Python 3.14.4
$ .venv/bin/python -c "import agentlab; print(agentlab.__file__)"
/home/afei/MyAgent/agentlab/__init__.py
```

### 3.2 目录结构定型

经过三次调整，最终确定：

| 方案 | 结果 | 结论 |
|---|---|---|
| `agentlab/src/agentlab/` | 项目根与包同名，且多一层 src | 弃用：名字重复，难读 |
| `agent/src/agentlab/` | 消除重名，但仍多一层 | 弃用：`src` 对个人项目是多余抽象 |
| **`MyAgent/agentlab/`** | **项目名 MyAgent，包名 agentlab** | **采用** |

命名规则：**目录名 = import 名**。`import agentlab` 之所以能工作，是因为有个叫 `agentlab` 的目录，里面有 `__init__.py`。

### 3.3 `types.py`（文件 1 / 约 220 行）

**职责**：定义 agent 在内存里流动的所有数据结构。零依赖、零业务逻辑。

包含：

| 类型 | 作用 |
|---|---|
| `Role` | `system` / `user` / `assistant` / `tool`（与 OpenAI 一致） |
| `StopReason` | `end_turn` / `tool_use` / `max_tokens` / `refusal`，是主循环的**判断依据** |
| `TextBlock` | 一段文本 |
| `ToolCallBlock` | 模型要求调用工具（`id` 是配对凭证；`arguments` 是 JSON **字符串**原文） |
| `ToolResultBlock` | 工具执行结果（`is_error` 给我们自己看，OpenAI 协议无此字段） |
| `Message` | 角色 + 内容块；提供 `system/user/assistant/tool/from_tool_results` 构造器与 `text/tool_calls/tool_results` 视图方法 |
| `ToolDefinition` | 给模型看的工具说明书，三字段等于 OpenAI 的 `function` 对象 |
| `Usage` | token 账本：`input/output/cached_input`，支持 `+` 累加 |
| `Completion` | 一次模型调用的完整结果 |

验证：

```bash
$ .venv/bin/python -c "import agentlab.types as t; print(t.Message.user('hi').role)"
user
```

设计要点（详见 `goal-and-design.md` 第 4 节）：

- 内容块而不是纯字符串——因为一条 assistant 消息里可以同时有解释和多个工具调用
- `frozen=True` + `tuple`——历史只追加，禁止回头改已发出的消息
- **OpenAI 原生**——`role="tool"`、`tool_calls`、`arguments` 用 JSON 字符串，
  都是协议原样；一条工具结果 = 一条 `role="tool"` 消息（`Message.from_tool_results` 返回元组）
- 缓存命中——`Usage.cached_input_tokens` 单独记，因为价格差一个数量级；
  它**包含在** `input_tokens` 内，`uncached_input_tokens` 是全价部分
- 命名——`ToolDefinition` 是**声明**（不能执行），将来 `Tool` 才是实现；两个名字成对，读代码不用猜哪个能跑

### 3.4 `agentlab/llm/base.py`（文件 2 / 约 180 行）

**职责**：定"主循环怎么跟模型说话"的规矩。不碰网络、不拼 JSON。

| 类型 | 作用 |
|---|---|
| `LLMError` | 所有调用失败的根；`retryable` 是类属性，不是实例字段 |
| `AuthError` | 401 / 403，不重试 |
| `BadRequestError` | 400 / 404 / 422，不重试，责任在我们（翻译错了） |
| `RateLimitError` | 429，可重试，带 `retry_after` |
| `ServerError` | 5xx，可重试 |
| `NetworkError` | 连不上 / 超时，可重试 |
| `ResponseFormatError` | HTTP 200 但 body 形状不对，不重试 |
| `error_from_status()` | 状态码 → 异常，集中在一处，避免各适配器分类不一致 |
| `LLMClient` | 抽象基类，只有 `model` + `complete(messages, tools)` |

验证（不联网跑通契约）：

```bash
$ .venv/bin/python -c "from agentlab.llm import LLMClient; LLMClient()"
TypeError: Can't instantiate abstract class LLMClient without an implementation for abstract methods 'complete', 'model'
```

设计要点：

- 错误消息里带处置建议（"检查 AGENTLAB_API_KEY"），光说"鉴权失败"等于把排查推给用户
- 响应体截断 300 字符并压成一行——5xx 常回整页 HTML
- `ResponseFormatError` 专治"HTTP 200 但结构不对"：这种错不进任何 `except`，
  会在下游炸成和真因无关的 `AttributeError`
- 用 `ABC` 不用 `Protocol`：漏实现方法在**实例化时**就报错
- 有它之后，主循环的测试可以全用假客户端，不需要网络

### 3.5 `agentlab/llm/openai_compat.py`（文件 3 / 372 行）

**职责**：实现 `LLMClient`——`Message` 列表 → OpenAI HTTP 请求，响应 JSON → `Completion`。
DeepSeek / Kimi / 通义兼容模式 / vLLM / Ollama 都能用。

结构上刻意分两半：**上半是纯函数（不联网），下半只剩发请求**。因为翻译才是 bug 高发区，纯函数用普通 assert 就能测。

命名约定（2026-12-01 定案，改过两次名；两次都记在变更记录里）：

- 三个纯函数叫 `messages_to_openai` / `tools_to_openai` / `openai_to_completion`：一律 `源_to_目标`，两端都写、顺序固定（源在前、目标在后）。目标按**形状**命名——线上 JSON 叫 `wire`，磁盘上一行叫 `record`（`session.py` 的 `_message_to_record`）。不用 `encode`/`decode`：那个动词只说"要变个形状"，没说变成什么；也不用 `to_openai_xxx`：源没进名字，反方向再配个 `parse_completion` 就成了两个没有共同规律的词。`anthropic_compat` 照样复用——它的目标同样是"该协议的 wire"。
- 类型叫 `ToolDefinition` 不叫 `ToolSpec`：它是给模型看的**声明**，不能执行；以后 `tools/base.py` 里能跑的才叫 `Tool`。
- `Completion` **保持不改**：它贴着 OpenAI 协议（`/chat/completions`、`completion_tokens`），改成 `ModelResponse` 反而丢掉这层对齐。

逐功能清单：

| 代码单元 | 行 | 做什么 | 关键取舍 |
|---|---|---|---|
| `_FINISH_REASON` | 56-61 | `finish_reason` → `StopReason` 查表 | 查不到的走兜底、**不抛异常**：厂商新增取值不该让整轮失败 |
| `messages_to_openai` | 72-130 | 四条角色分支（`Message` → 线上 JSON） | `tool` 一块一条消息；`assistant` 无内容提前拦；`arguments` 原样透传 |
| `tools_to_openai` | 133-150 | `ToolDefinition` 套两层壳 | `parameters` 不解析，只透传 |
| `_openai_to_usage` | 152-178 | token 账本 | 兼容 OpenAI `prompt_tokens_details.cached_tokens` 与 DeepSeek `prompt_cache_hit_tokens` |
| `openai_to_completion` | 180-253 | 响应 JSON → `Completion` | 逐字段校验，缺字段报 `ResponseFormatError` 而不是在下游炸 |
| `_preview` | 255-264 | 压一行 + 截断 300 | 防止一整页 HTML 打进终端 |
| `OpenAIClient.__init__` | 266-302 | 存 key/model/url，建或注入 http | `httpx` 自带重试必须关（`retries=0`）；`_owns_http` 记所有权 |
| `from_env` | 304-312 | 读三个环境变量 | **不加载 `.env`**：改进程环境是 `cli.py` 的事 |
| `complete` | 314-358 | 组装 payload → POST → 分类错误 → 解析 | `tools` 为空时**不加这个字段**；`from exc` 保留原始堆栈 |
| `aclose` | 360-364 | 释放连接池 | 只关自己创建的，注入的不动 |
| `_retry_after` | 366-372 | 读 `Retry-After` 头 | 只认数字秒；HTTP-date 格式读不出，返回 `None` 让重试器自己估 |

几个容易踩的代码点：

```python
# 1) tool 结果：一条块一条消息，is_error 在这里被丢弃（协议没有这个字段）
for block in msg.tool_results():
    out.append({"role": "tool", "tool_call_id": block.tool_call_id,
                "content": block.content})

# 2) assistant：有工具无文本时 content 必须是 None，给 "" 有的服务会 400
item = {"role": "assistant", "content": text or None}

# 3) arguments 本来就是 JSON 字符串，再 dumps 一次 = 双层转义
"arguments": call.arguments or "{}"

# 4) 只有传了工具才加 tools 字段（空数组有的服务报 400）
if tools:
    payload["tools"] = tools_to_openai(tools)
```

验证（`/tmp/verify_openai_compat.py`，全程 `httpx.MockTransport`，不联网、不填 key；下文的函数名已按 2026-12-01 的新名字更新，那次只改名不改逻辑，输出内容未变）：

```
$ .venv/bin/python /tmp/verify_openai_compat.py

=== 1. messages_to_openai：文本 + 两个并行工具调用 + 两条工具结果 ===（节选）
{"role": "assistant", "content": "我先看这两个文件",
 "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\":\"a.py\"}"}}, {...第二个略}]}
{"role": "tool", "tool_call_id": "call_1", "content": "print(1)"}
{"role": "tool", "tool_call_id": "call_2", "content": "Permission denied"}

=== 2. tools_to_openai ===
[{"type": "function", "function": {"name": "read_file", "description": "读一个文件",
  "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]

=== 3. wire_to_completion：finish_reason=tool_calls + DeepSeek 缓存命中 ===
stop_reason = tool_use
text        = '我查一下'
tool_calls  = [('call_x', 'read_file', '{"path":"a.py"}')]
usage       = Usage(input_tokens=1200, output_tokens=30, cached_input_tokens=1024) | total = 1230 | 全价输入 = 176

=== 4. wire_to_completion：没见过的 finish_reason 走兜底（不抛异常） ===
stop_reason = end_turn | usage = Usage(input_tokens=0, output_tokens=0, cached_input_tokens=0)

=== 5. 真报错 A：assistant 既没文本也没工具调用 ===
BadRequestError: assistant 消息既没有文本也没有工具调用，发出去必被拒

=== 6. 真报错 B：HTTP 200 但 body 没有 choices ===
ResponseFormatError: 响应里没有 choices：{"error": "something"}

=== 7. OpenAIClient.complete()：MockTransport，记录发出去的请求 ===
实际请求 URL : https://example.invalid/v1/chat/completions
Authorization: Bearer sk-fake
请求 messages: [{'role': 'user', 'content': '你好'}]
请求带 tools : True
--> Completion: tool_use deepseek-flash Usage(input_tokens=1200, output_tokens=30, cached_input_tokens=1024)
aclose() 后注入的 client 仍可复用: True

AuthError (status=401, retryable=False): 鉴权失败(401)：检查 AGENTLAB_API_KEY 是否正确、是否过期 | {"error":{"message":"Invalid API key"}}

NetworkError: 连接 http://127.0.0.1:9 失败：All connection attempts failed
```

静态检查：`ruff check agentlab` → `All checks passed!`；`python -m mypy agentlab` → `Success: no issues found in 5 source files`。

设计要点：

- **转换与传输分离**：`messages_to_openai` / `tools_to_openai` / `openai_to_completion` 都是纯函数，不联网就能测；`complete()` 只剩"发请求 + 分类错误"。
- **编码错误提前拦**：`assistant` 既无文本也无工具调用时直接抛 `BadRequestError`，而不是等服务端回一个看不懂的 400。
- **`is_error` 在发请求时丢弃**：OpenAI 协议没有这个字段，它只活在我们自己的历史与 UI 里；模型看到的是错误文本。
- **未知 `finish_reason` 兜底是"猜"**：有工具调用判 `tool_use`，否则 `end_turn`。全文件唯一不按字段原样走的地方。
- **不重试、不打印、不流式**：`stream=False` 写死；429 只抛带 `retry_after` 的 `RateLimitError`；渲染归 `cli.py`。
- 诚实记录两处小瑕疵：`_preview` 与 `base._short` 逻辑重复（因 `_short` 是私有）；`_retry_after` 不解析 HTTP-date 格式。

### 3.6 `agentlab/tools/base.py`（文件 4 / 188 行）+ `agentlab/tools/__init__.py`（21 行）

**职责**：只定工具的形状——声明（`ToolDefinition` 由类属性生成）、实现（`Tool.run`）、结果（`ToolResult`）、截断（`truncate_output`）。**校验、超时、兜异常、查表都不在这里**，留给下一个文件 `registry.py`。

不 import 网络、不 import 文件系统、不知道 agent 存在，因此测它只需要普通对象。

逐功能清单：

| 代码单元 | 行 | 做什么 | 关键取舍 |
|---|---|---|---|
| `ToolResult` | 38-66 | 结果三字段：`content` / `is_error` / `truncated` | 失败是**正常返回**而不是异常；`truncated` 只给我们自己看，不进协议 |
| `ToolResult.success` / `.fail` | 50-59 | 两种构造快捷方式（原来叫 `ok`，和 `fail` 不对称，改成同样说清"这次调用怎么了"的 `success`） | 让 `return ToolResult.fail("文件不存在")` 一眼看出是失败分支 |
| `ToolResult.to_block` | 58-66 | → `ToolResultBlock` | `tool_call_id` 必须来自模型给的那个 id；配错时所有结构都合法，只有模型会串味 |
| `ToolError` | 72-80 | 能解释清楚的失败 | 与"我们的 bug"分开：前者消息原样给模型，后者进日志带 traceback |
| `Tool` | 87-127 | 三属性 + `definition` + 抽象 `run` | `definition` 由类属性现算，声明与执行共用同一份 `parameters`，不会漂 |
| `Tool.definition` | 101-114 | 类属性 → `ToolDefinition` | 缺 `name` / `parameters` 在这里就抛 `ValueError`（注册期发现，不是等模型点名） |
| `Tool.run` | 116-127 | `async def run(args: Mapping) -> ToolResult` | 收 Mapping 不收 `**kwargs`：JSON 键名任意，且错误信息要能点名是哪个键 |
| `truncate_output` | 140-180 | 超长砍中间，返回 `(文本, 是否截断)` | 头尾都留；切口**对齐行边界**（否则模型会以为结构到此为止）；`head_ratio` 按工具调比例；仍只是兜底 |

验证（`/tmp/verify_tools_base.py`，纯内存）：

```
=== 1. Tool.definition：给模型看的那份声明 ===
ToolDefinition(name='echo', description='把输入原样返回，用来验证工具协议',
               parameters={'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']})

[{"type": "function", "function": {"name": "echo", "description": "把输入原样返回，用来验证工具协议",
  "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}]

=== 2. run → ToolResult → to_block → tool 消息（is_error 在这里被协议丢掉） ===
成功 : ToolResult(content='hi', is_error=False, truncated=False)
失败 : ToolResult(content='参数类型不对：text 应为 string', is_error=True, truncated=False)
{"role": "assistant", "content": null, "tool_calls": [{"id": "call_1", ...}, {"id": "call_2", ...}]}
{"role": "tool", "tool_call_id": "call_1", "content": "hi"}
{"role": "tool", "tool_call_id": "call_2", "content": "参数类型不对：text 应为 string"}
回填块里 is_error 还在（本地): [False, True]

=== 3. 忘写 parameters：访问 definition 时直接炸，不进请求 ===
ValueError: NoParamsTool 缺 name 或 parameters：parameters 至少要 {'type': 'object', 'properties': {}}

=== 4. 执行不下去抛 ToolError，由调用方兜住 ===
ToolError: 目标路径越界：../../etc/passwd（只能在工作区内操作）

=== 5. truncate_output：短的不动，长的砍中间 ===
短文本: 'print(1)' | 截断 = False
原文长度: 55000
截断 = True | 返回长度: 24000
切口前最后一行: 'line 01089'
切口后第一行  : 'line 03910'
结尾 : ' 04996\nline 04997\nline 04998\nline 04999\n'

=== 6. 自定义上限（limit=100） ===
截断 = True | 返回长度: 108
'line 00000\nline 00001\nline 00002\nline 00003\n… [中间省略 54913 字符] …\nline 04996\nline 04997\nline 04998\nline 04999\n'

=== 7. head_ratio：traceback 场景只留头部 1/4 ===
头段行数 = 22 | 尾段行数 = 69

=== 8. 非法 head_ratio 与超长单行（没有换行可对齐） ===
ValueError: head_ratio 必须在 (0, 1) 之间，收到 1.5
单行 50000 字符 → 截断 = True | 返回: 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' … 'AAAAAAAAAAAAAAA'
```

（第 5/6 条与改动前对比：之前切口落在 `line 0` / `04995` 这种半行上，返回长度 24021；现在首尾都是完整行，长度 24000。单行无换行时退化为硬切，见第 8 条。）

静态检查：`ruff check agentlab` → `All checks passed!`（首次跑出 2 个 `UP037`：`"ToolResult"` 不该加引号，因已 `from __future__ import annotations`，已修）；`python -m mypy agentlab` → `Success: no issues found in 7 source files`。

设计要点：

- **声明与实现共用一份 `parameters`**：发给模型的和用来校验的是同一个对象，杜绝"文档写 A、代码查 B"。
- **结果只收字符串**：它最终要进 prompt，模型只读文本；结构化值进 prompt 前总得序列化，那就在工具里做完，顺带逼着想清楚"这个对象打印出来模型能看懂吗"。
- **失败是数据（4.4 的落地）**：`ToolResult(is_error=True)` 正常返回，模型读到"文件不存在"会自己换路；只有实现层面走不下去才抛 `ToolError`。
- **截断砍中间，但不切半行**：头尾都有决定性信息（报错结论在末尾、import/定义在开头）。切口对齐行边界——半行会让模型以为结构到此为止，据此 `edit_file` 必然匹配不上。实测 55000 字符 → 24000，首行 `line 01089`、末行 `line 03910` 都完整。
- **`head_ratio` 留出按内容调的门**：默认 0.5；`bash` 的 traceback 结论在末尾可给 0.25，`grep` 命中在前面可给 0.8。现在没人传非默认值，参数先摆好。
- **截断只是兜底，不是解法**：真正的解法是工具自带分页（`read_file` 的 offset/limit），让长输出一开始就不整段塞进来。已列为 `registry.py` / `builtin/fs.py` 的验收项。
- **不做的**：schema 校验、超时、重试、注册表——全在 `registry.py`；`truncate_output` 只被它调用，且它不知道自己在截什么（不按工具语义做启发式）。

---

### 3.7 `main.py`（服务主入口，378 行）

> **2026-11-27 已删除**：Web 形态整个撤掉（`main.py`、`frontend/`、`serve.sh`），CLI 是唯一形态。
> 本节留作存档——端点设计、错误码映射、日志分诊这三块经验在写 `cli.py` 时仍然适用。

一句话职责：**把库装配成一个一直开着的服务**，让"新增一个能力 → 重启 → 发一条请求"成为验证方式。断言只能证明"没坏"，服务才能证明"能用"：模型怎么答、花了多少 token、工具有没有真被调用，全都看得见。

四个端点：

| 端点 | 作用 |
|---|---|
| `GET /health` | 活着吗？`version` / `model` / `tools` / `uptime_s` |
| `GET /tools` | 已注册工具清单：`registry.definitions()` 原样返回 |
| `POST /chat` | 一次 agent 任务（内部多轮），返回 `text` / `reasoning` / `tool_calls` / `stop_reason` / `usage` / `steps` / `latency_ms` / `session_id` / `history_messages`；请求带 `session_id` 则接着该会话的历史 |
| `GET /` | 网页版对话测试台（`include_in_schema=False`，不进 `/docs`） |

真实输出（`python main.py --port 8011` 之后）：

```
INFO:     [启动] 工作区=/home/afei/MyAgent 工具=5 个：read_file, write_file, edit_file, list_files, grep

$ curl -s 127.0.0.1:8011/health
{"status":"ok","version":"0.1.0","model":"deepseek-flash","tools":5,"uptime_s":5.0}

$ curl -s 127.0.0.1:8011/tools
工具数: 5
- read_file  参数: ['path', 'offset', 'limit']  必填: ['path']
- write_file 参数: ['path', 'content']  必填: ['path', 'content']
- edit_file  参数: ['path', 'old_text', 'new_text']  必填: ['path', 'old_text', 'new_text']
- list_files 参数: ['path', 'depth']  必填: []
- grep       参数: ['pattern', 'path', 'glob', 'max_matches']  必填: ['pattern']
（每项完整内容：name / description / parameters，其中 parameters 就是
 "type": "object" + properties + required + "additionalProperties": false 那份 JSON Schema）

$ curl -s -X POST 127.0.0.1:8011/chat -H 'content-type: application/json' \
       -d '{"text":"读一下 README.md 的前 5 行，用一句话概括"}'
{"text":"README.md 前 5 行说明：这是一个名为 MyAgent 的项目，它不用任何 agent 框架…",
 "reasoning":"<推理模型才有，可能是 null>","tool_calls":[],"stop_reason":"end_turn",
 "usage":{"input_tokens":2207,"output_tokens":140,"cached_input_tokens":1792},
 "steps":2,"latency_ms":1876}
   ↑ steps=2：第 1 轮模型要 read_file → 执行 → 结果回填；第 2 轮才给出总结。
     tool_calls 为空是因为**最后一轮**没有调用，任务中的调用都已执行完

$ curl -s -X POST 127.0.0.1:8011/chat -H 'content-type: application/json' \
       -d '{"text":"9.11 和 9.9 哪个大？只答结论"}'
{"text":"9.9 大。","reasoning":"The user asks: which is bigger…","stop_reason":"end_turn","steps":1,…}

一个任务在日志里的形状（每轮一行 [loop]，收尾一行 [chat]）：
INFO:     [think] step=2 Read the first 10 lines. Now summarize in one sentence…
INFO:     [loop] step=1 stop=tool_use tools=read_file in=1021 out=55 cached=768 882ms
INFO:     [loop] step=2 stop=end_turn tools=- in=1186 out=85 cached=1024 990ms
INFO:     [chat] sys=无 user='读一下 README.md 的前 5 行，用一句话概括' → 'README.md 前 5 行说明：…' | stop=end_turn steps=2 in=2207 out=140 cached=1792 1876ms

`deepseek-flash` 默认带思考（`reasoning_effort=high`），但服务端**不保证每轮都给**：
实测同一工具任务连发 3 次，只有 1 次的第二轮带 `reasoning_content`。日志里有就记，没有就跳过。

$ curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8011/chat \
       -H 'content-type: application/json' -d '{}'
422        ← pydantic 直接挡掉缺 text 的请求，不浪费一次模型调用

$ curl -s 127.0.0.1:8011/openapi.json | ... → 路径: ['/health', '/tools', '/chat']
```

`/tools` 用 `response_model=list[ToolDefinition]`，直接复用 `types.py` 的 dataclass，不另立 `ToolInfo` 镜像类——理由同 2026-11-23 删 `UsageOut` 那次：写两遍必然漂移。

设计要点：

- **只做装配**：读 `.env`、造 client、挂路由、把异常翻成状态码。协议转换在 `llm/`、工具在 `tools/`、多轮在 `agent.py`，都不进这里。
- **`load_dotenv()` 放在入口**：库只读 `os.environ` 这条边界不破——改进程环境是入口的职责。
- **client 进程内复用**：`lifespan` 里建一次、退出时 `aclose()`。请求级新建会把连接池的复用全丢掉，每次都重新 TLS 握手。
- **注册表也在 `lifespan` 里建**：`ToolRegistry()` + `make_file_tools(Path.cwd())`。注册失败（重名 / Schema 非法）直接抛，服务起不来——作者级错误不该等模型点到才发现。挂 `app.state.registry` 而非模块全局：测试时可以起多份互不干扰。
- **工作区取启动目录**：`Path.cwd()`。换目录启动就是换一个工作区，该由人决定，不写死在文件里；启动日志把工作区与工具名一起打出来，避免"以为在 A 目录其实在 B"。
- **异常翻译成状态码**：`AuthError→401`、`BadRequestError→400`、`RateLimitError→429`、`NetworkError→503`、其余 `502`，body 统一 `{"error": {"type", "message"}}`。调用方看状态码就知道是谁的问题。
- **`arguments` 原样透出**：它是 JSON 字符串，解析与校验是注册表的职责，路由不越界。
- **思考放 `Completion.reasoning`，不进 `Message`**：DeepSeek 的 reasoner 明确拒绝回传 `reasoning_content`（400），塞进消息迟早有人把它发回模型。日志里独立一行 `[think]`（截 300 字），全文在响应的 `reasoning` 字段；`wire_to_completion` 同时认 `reasoning_content` 与 `reasoning` 两个键名。
- **`steps` 字段暴露循环深度**：1 = 一问一答没用到工具，>1 = 主循环执行过工具。`tool_calls` 只反映最后一轮；任务中真正执行过的调用在 `agent.py` 的 `[loop]` 日志与轨迹里。
- **步数上限翻成 500**：`StepLimitError` 单独挂 handler，返回 `{"error": {"type": "StepLimitError", ...}}`，不静默给半成品。
- **`model` 是服务端回显，可能是别名**：`GET /models` 只列 `deepseek-flash`（DeepSeek-V4.1-Flash）与 `deepseek-v4-pro`；写 `deepseek-chat` / `deepseek-reasoner` 也能通，回显统一是 `deepseek-flash`（网关的旧名映射）。判据以 `/models` 的 id 为准。
- **思考在工具调用时可能缺席**：`deepseek-flash` 的 `reasoning_effort` 默认 `high`，实测纯问答返回 `reasoning_content`，而发起 `tool_calls` 时该字段为空；把 effort 降到 `low` 则工具场景也返回。客户端目前不透传 `reasoning_effort`，用默认值。
- **`--reload` 需要 `watchfiles`**：当前只装了纯 `uvicorn`，要用它得先 `uv pip install watchfiles`；否则手动 Ctrl-C 重启。
- **`_setup_logging()` 幂等**：`--reload` 时子进程只 import 模块、不走 `main()`，所以 `lifespan` 里也调一次。不判空就会挂两个 handler、每行日志吐两遍。

### 3.8 `core/agent.py`（文件 7 / 155 行）：agent 主循环

一句话职责：**把"模型说要调工具"变成"工具真的被调用、结果真的回到模型"**。前面所有文件都在为这 40 行循环做准备。

核心只有四个动作，跑在 `max_steps` 上限内：

```python
completion = await self.client.complete(messages, tools=tools)
tool_calls = completion.message.tool_calls()
messages.append(completion.message)
if not tool_calls:
    return AgentResult(...)                     # 收工
tool_results = await self.registry.execute_all(tool_calls)
messages.extend(Message.from_tool_results(tool_results))
```

命名约定：`last_llm_text`（最后一轮回答，区别于 `messages` 里的中间文本）、`system_prompt`、`total_usage`、`tool_calls`、`tool_results`——变量名带前缀是为了在 `run()` 里一眼看出"这是哪一层的什么"。

设计决策：

- **先入历史再判断收工**：`messages.append(completion.message)` 写在 `if not tool_calls` 之前，收工时轨迹里也带着最后一条 assistant，回放不缺尾巴。
- **`tools` 在循环外取一次**：工具清单在任务期间不变，每轮重建 Schema 是纯浪费。
- **并行执行靠 `execute_all`**：一条 assistant 消息可以带多个 `tool_calls`，串行等于把延迟相加；保序与配对由注册表负责。
- **步数用完抛 `StepLimitError`**：不返回半成品。真正要防的不是模型笨，而是它在两个工具之间来回试探、每轮都以为有进展。
- **usage 累加**：`Usage.__add__` 早就在 types 里，账要算整个任务（`total_usage`），不是最后一轮。
- **思考每轮打 `[think]`（截 300 字）**：模型"为什么这么答"是排查选错工具的第一手材料；服务端不给就跳过。

实测（真实模型 + 真实文件系统，`/tmp/verify_loop.py`）：

| 用例 | 结果 |
|---|---|
| 读 README 前 20 行并概括 | steps=2，轨迹 user → assistant(read_file) → tool → assistant(总结) |
| 读不存在的文件 | steps=2，模型并行调 read_file + list_files，拿到错误后改用 list_files 的结果回答，没有崩 |
| `max_steps=1` 的任务 | 抛 `StepLimitError`，`last_message` 是最后一条 tool 结果 |

一个真实的坑：`agentlab` 的 logger 默认没人配 handler，`[loop]`/`[think]` 会静默丢失。`main._setup_logging()` 里把 handler 同时挂到 `agentlab` logger——库不配 handler 是对的，"谁接进服务谁负责配"。

logger 命名已统一到**模块导入路径**：`agentlab.main`（入口）、`agentlab.loop`、`agentlab.tools`。此前 `main.py` 用 `myagent`、`registry.py` 用 `myagent.tools`——项目早期叫 MyAgent 的遗留，`myagent.tools` 不在 `agentlab` 层级下，一旦往里加日志就会绕过 handler 静默丢失。

### 3.9 `agentlab/session.py`（文件 8 / 125 行）：会话

一句话：**让同一个 `session_id` 的第二句能接上第一句。**

一个会话就是"一串消息 + 一把锁"：

| 部分 | 职责 |
|---|---|
| `Session` | `id` + `messages` + 时间戳 + `asyncio.Lock`，只有 `trim()` 一个方法 |
| `Session.trim()` | 裁到上限内：`system` 永不丢；丢 `assistant(tool_calls)` 时，把它后面连续的 `tool` 消息**一起**丢 |
| `SessionStore.get_session()` | 查表/建表（get-or-create），全局锁只保护这一小段，不占着跑任务 |
| `SessionStore.save_session()` | 用 `AgentResult.messages` **整体替换**（不是追加）再裁剪 |

三个关键决定：

- **成对裁剪**：只删 `assistant(tool_calls)` 不留 `tool`，下一次请求直接 400。这是本文件唯一的正确性红线。
- **每会话一把锁**：锁罩住"读历史 → 跑任务 → 写回"整段。两个并发请求各读一份、各写回，后写的会覆盖先写的。
- **`system` 只在第一轮生效**：`main.py` 续聊时传 `system_prompt=None`，历史里那条继续用；实测第二轮传"你是小蓝"仍答"你是小红"。

`Agent.run()` 相应加了 `history` 参数，`_start()` 里 `list(history)` 先拷一份，避免改到 session 的 list。

实测（`/tmp/verify_session.py` + `/tmp/verify_session2.py`）：

```
1 新会话 demo1  : hist=0 steps=1 text='记住了'
2 同会话 demo1  : hist=2 steps=1 text='阿飞'
3 另一会话 demo2: hist=0 steps=3 text='我不知道你的名字。'

[裁剪] 原 37 条 → 10 条，丢 27 条；首条=system；孤立 tool 消息数=0
[裁剪] 角色序列=['system','user','assistant','tool','user','assistant','tool',…]
[system] 第二轮（传小蓝）text='小红' hist=3
```

并发（同一 id 两个请求同时发）：

```
hist=7 text='好'
hist=0 text='阿飞'
```

`hist` 是 0 与 7 而不是两个 0，说明第二个请求等到第一个写完才读历史。**注意**："hist=0 却答出阿飞"不是会话串了——模型自己 `grep` 了 `log/` 目录，从历史日志里读到的（这正是 3.14 记的问题：权限层撤掉后，它重新变为未解决，见第 7 节）。

故意没做：**不落盘**（重启即丢）、**条数上限不是 token 上限**（精确预算留给 `context.py`）、**无鉴权**（猜到 id 就能接上）。淘汰会话时只淘汰空闲的，全在跑就宁可暂时超限。

### 3.10 `frontend/index.html`（对话测试台，约 14 KB）

> **2026-11-27 已删除**：网页测试台随 Web 壳一起移除。保留本节是因为"单文件、零构建、无 CDN"的实验结论，
> 对将来任何界面（包括 CLI 的渲染）仍然成立。

一句话职责：**让人用鼠标就能把 `/chat` 的每条返回都看全**，不用背 curl 参数。

单文件、零构建、不引 CDN（离线可用），`GET /` 由 `main.py` 的 `FileResponse` 直接吐出来。改 HTML 只需刷新浏览器，不用重启服务；只有改 `main.py` 才需要重启。

界面上刻意暴露的信息（都是排查时真正会看的）：

| 位置 | 显示什么 | 为什么值得看 |
|---|---|---|
| 顶栏胶囊 | `/health` 的 model / version / uptime，15 秒轮询 | 服务挂了立刻变红，不用去翻终端 |
| 顶栏统计 | 本会话累计 input / output tokens | 多轮试错的成本一眼可见 |
| 每条回复下方 | `stop_reason` · 服务端 `latency_ms` · in/out · 浏览器测的 `rtt` | `latency_ms` 与服务端一致；`rtt` 比它大的是网络+渲染开销 |
| `cached N`（黄色） | DeepSeek 上下文缓存命中的 token 数 | 为后面做成本控制留观测点 |
| 工具调用块 | 模型要求调用的工具名、id、`arguments` 原文 | `arguments` 故意不解析——注册表没实现前，看原文才知道模型想干什么 |
| 失败气泡 | `HTTP 状态码 + error.type + message` | 401/404/422/503 的区分直接体现在颜色和文案上 |
| `steps` | 本次任务跑了几轮模型 | 1 = 没用到工具；>1 = 执行过工具调用 |

几个体验细节：Enter 发送、Shift+Enter 换行（中文输入法组合中不误发）、输入框随内容长高、请求中禁用发送并显示三个点、system prompt 存在 `localStorage` 里免重输、"清空"重置会话与统计。

验证：`curl -s -o /dev/null -w '%{http_code}' localhost:8000/` → `200`；`node --check` 检查内联 JS 无语法错误；`/docs` 不受影响（307→`/docs`，仍 200）。

### 3.11 `agentlab/tools/registry.py`（文件 5 / 226 行）

一句话职责：**把"模型说了一句 tool_call"变成"一条可以回填给模型的 tool 结果"**，中间六道守门（下表把"兜异常"拆成两行说）：

| 守门 | 失败时怎么处理 | 为什么这样 |
|---|---|---|
| 查表 | 失败结果，附当前可用工具清单 | 模型点错名字是常事，给它清单下一轮就能改 |
| 解析 `arguments` | 失败结果，带 `JSONDecodeError` 的 msg + 位置 | 原串截 200 字符回显，模型才知道自己哪儿写错了 |
| JSON Schema 校验 | 失败结果，只报**第一处** | 一次改一个更容易改对；五条错误一起塞回去小模型会连改错三处 |
| 超时 | 失败结果（`asyncio.wait_for`） | 工具卡死不能把主循环一起拖住 |
| `ToolError` | 消息**原样**给模型 | 意料之中的坏输入，模型看了能换路 |
| 其他异常 | 日志带 traceback，回填"内部错误" | 那是我们的 bug，堆栈给模型没用 |
| 截断 | 正常结果 + `truncated=True` + 一句可执行的下一步 | 只说"被截断"模型会重试同一个调用 |

注册期就炸的三件事：重名、缺 `name`/`parameters`、`parameters` 不是合法 JSON Schema
（`Draft202012Validator.check_schema` 在注册时跑一遍，Schema 只编译一次）。

公开面只有四个方法：`register` / `definitions()` / `execute(call)` / `execute_all(calls)`，
外加 `names()`、`__len__`、`__contains__`。`execute` 用 `call.id` 原样配对，
`execute_all` 用 `asyncio.gather` 并行且保序。

验证（`/tmp/verify_registry.py`，5 个假工具，全内存、不联网；`timeout_s=0.2`、`max_chars=2000`）：

```
=== 2. 注册期就炸 ===
Echo     → ValueError: 工具名重复：'echo'，已被 Echo 占用
NoParams → ValueError: NoParams 缺 name 或 parameters：parameters 至少要 {'type': 'object', 'properties': {}}
BadSchema→ ValueError: badschema 的 parameters 不是合法 JSON Schema：'nonsense' is not valid under any of the given schemas

=== 3. 查表失败 ===
没有名为 'read_file' 的工具。当前可用：echo、slow、faulty、strict、big    (is_error=True)

=== 4/5. 解析与校验 ===
arguments 不是合法 JSON（Illegal trailing comma before end of object，位置 12）：{"text": "a",}
参数不合法：(根) → 'text' is a required property
参数不合法：text → 1 is not of type 'string'
参数不合法：n → 99 is greater than the maximum of 10

=== 6/7. 正常执行与 ToolError ===
tool_call_id='call_abc' content='echo: hi' is_error=False
目标路径越界：../../etc/passwd（只能在工作区内操作）            (is_error=True)

=== 8. 超时 ===
slow 执行超时（超过 0.2 秒），已放弃本次调用。请缩小范围或换个方式再试。 | 实际耗时 0.20s

=== 9. 未预期异常 ===
ERROR myagent.tools: 工具 faulty 抛出未预期异常（这是实现问题，不是模型的问题）
RuntimeError: 数据库连接串拼错了          ← traceback 只进日志
回填：faulty 内部错误，已记录日志。请换一种方式继续，不要重复同样的调用。

=== 10/11. 截断与并行 ===
长度 = 1788 | ≤ 2000 = True | is_error = False
结尾：…[结果已截断] 原文 52000 字符，这里只保留了头尾共 1684 字符。请改用该工具的分页参数（例如 read_file 的 offset / limit、grep 的匹配上限）缩小范围后再调用一次。
耗时 0.000s（三个调用共享 0.2s 超时预算）→ c1: n=1 / c2: n=2 / c3: 参数不合法
```

静态检查：`ruff check agentlab` → `All checks passed!`；`python -m mypy agentlab` → `Success: no issues found in 8 source files`
（为此新增 dev 依赖 `types-jsonschema`：jsonschema 本体不带 `py.typed`，不给存根就得为它关掉 strict）。

设计要点：

- **失败一律是数据**：前五道守门全部返回 `ToolResult(is_error=True)`，不抛异常。参数写错、工具不存在都是模型能自己纠正的事。
- **校验用同一份 `parameters`**：发给模型的和用来校验的是同一个对象（`Tool.definition` 现算），文档与行为不会漂。
- **编译一次，调用多次**：`Draft202012Validator` 在 `register` 时建好存着，调用时不再解析 Schema。
- **三类失败分开写**：`ToolError`（模型的锅）/ 超时（环境的锅）/ 其他异常（我们的锅），前两者不写日志、后者写 traceback。混成一个 `except Exception` 会让日志里全是模型写错参数。
- **`max_chars` 管整块文本**：截断前先让出 300 字符给提示语和截断标记，否则"截到 24000"实际回填 24300。行对齐本身还有几十字符误差，见 `truncate_output`。
- **诚实记录**：`execute_all` 目前是 `gather` 全并发，没有并发上限——一轮里几十个调用时会同时开几十个协程，等 `fs.py` 落地后按需加信号量。

### 3.12 `agentlab/tools/builtin/fs.py`（文件 6 / 509 行）

一句话：**五个能真碰磁盘的工具，共用一份工作区检查。**

| 工具 | 干什么 | 关键约束 |
|---|---|---|
| `read_file` | 按行读 | `offset`/`limit`；头部标「第 N–M 行 / 共 K 行」+「用 offset=X 继续」 |
| `write_file` | 整体写 | 父目录自动创建；回报"已新建/已覆盖 + 原字节数" |
| `edit_file` | 精确替换 | 必须唯一命中：0 次、多次都失败，并说清怎么补 |
| `list_files` | 看目录 | 跳过 `.git/.venv` 等；深度优先；上限 200 条 |
| `grep` | 正则搜索 | 命中上限 50、扫描上限 2000 文件；跳过二进制与 >2 MB |

工作区（`_Workspace`）是所有工具的唯一前提：

- 构造时 `root.resolve()`；每个路径 `resolve()` 后用 `relative_to(root)` 判断越界。
- 因为 `resolve()` 会跟穿符号链接，**根目录里放一个指向 `/etc/passwd` 的软链接也会被拦住**（实测见下），只比字符串前缀拦不住这种。
- 报错与结果里给**相对路径**（`display()`），短，也不泄漏本机目录布局。
- `files()` 统一做三件事：跳过 `IGNORE_DIRS`、排序（`rglob` 顺序依赖文件系统，两次跑出不同顺序会误导模型）、限量。

两个实现要点：

- **阻塞 IO 全走 `asyncio.to_thread`**：registry 用 `gather` 并发调工具，直接在事件循环里 `read_bytes()` 会把并发变回串行。
- **分页在工具层做**：`read_file` 的 offset/limit、`grep` 的 max_matches 是主手段，registry 的 `truncate_output` 只做最后一道闸。

真实验证（`/tmp/verify_fs.py`，20 组用例，`ToolRegistry(timeout_s=5, max_chars=3000)`）：

```
--- 8. 路径越界 ../../etc/passwd ---
ERR 路径越界：'../../etc/passwd' 解析后是 /etc/passwd，不在工作区 /tmp/fsdemo 内。请改用相对工作区的路径，例如 agentlab/types.py。
--- 10. 软链接逃逸（根内 evil.txt → /etc/passwd）---
ERR 路径越界：'evil.txt' 解析后是 /etc/passwd，不在工作区 /tmp/fsdemo 内。
--- 3. 分页 ---
OK  src/app.py  第 7–10 行 / 共 10 行（前面还有 6 行）
--- 7. 二进制 ---
ERR binary.bin 看起来是二进制文件（前 4KB 含 NUL 字节）；read_file 只读文本
--- 13/14/15. edit_file ---
OK  已修改 src/app.py（从第 6 行起替换 1 处；文件现在 10 行）
ERR 在 src/app.py 里没找到 old_text。请先用 read_file 确认原文：缩进、空行、行尾空格、引号必须完全一致。
ERR old_text 在 src/app.py 里出现了 2 次，无法确定改哪一处。请把它扩大到能唯一定位，例如带上相邻的一两行。
--- 16/19. grep ---
OK  匹配 3 处：src/app.py:3: def greet... / :6: def twice(x: int)... / :9: def twice_again...
OK  匹配 2 处（max_matches=2）…（已到上限 2 条，可能还有更多：加上 glob 或收紧 pattern）
--- 20. read_file big.txt limit=2000 → registry 闸门 ---
总长度 = 2822（≤ 3000）结尾：[结果已截断] 原文 20048 字符，这里只保留了头尾共 2718 字符。请改用 offset/limit …
--- 1. list_files（.venv 被跳过，深度优先）---
src/ → src/app.py → big.txt → binary.bin → evil.txt → README.md   共 6 项
```

`list_files` 第一版是广度优先，输出把 `src/app.py` 排到了最后（像乱序），改成递归深度优先后目录紧跟自己的内容。

已知取舍（都没有瞒着）：

- **不做原子写**：`write_text` 直接覆盖，写到一半断电会留半截文件。等真有并发写需求再上临时文件 + `os.replace`。
- **`edit_file` 是字符串替换**，不做 diff/patch：简单、可预测，代价是模型必须逐字符给对原文。
- **不读 `.gitignore`**：只跳过固定的 `IGNORE_DIRS`。要跟 `.gitignore` 得引入解析器或 `git check-ignore`，现在不值得。
- **只搜 UTF-8**：GBK 文件会被 grep 静默跳过（read_file 会报编码错）。

### 3.13 `agentlab/context.py`（文件 9 / 162 行）：上下文预算

一句话：**发送前按 token 估一遍，超了先压早期工具结果，再成对丢消息。**

`session.py` 的 60 条上限只保证"历史不会无限长"，管不住"这一发会不会撑爆窗口"——
一条 `read_file` 可能是三万字符，一条 `user` 通常几十字。

| 手段 | 顺序 | 说明 |
|---|---|---|
| 压缩工具结果 | 1 | 只留前 `tool_keep_chars` 字符 + `…[已压缩：原文 N 字符]`，`tool_call_id` 不动 |
| 成对丢弃 | 2 | `assistant(tool_calls)` 和它的 `tool` 消息一起走，和 `trim()` 同一条红线 |
| 永不牺牲 | — | `system` 与最近 `keep_recent` 条 |

三个决定：

- **先压内容再丢消息**：丢一条 tool 结果，模型会忘了查过什么、再查一遍；压成摘要，它至少知道自己查过。
- **不追求精确**：没有 tokenizer，按 2 字符 ≈ 1 token 粗估，误差三成以上。它的职责是闸门，不是账本。
- **宁可超也不砍现场**：最近 `keep_recent` 条里若有大工具结果，压完仍可能超预算——保现场优先。

实测（`/tmp/verify_ctx.py` + `/tmp/verify_loop_ctx.py`）：

```
1) 未超预算        changed=False before=12 after=12
2) 超一点          squeezed=8 dropped=16 20256→4056，system 保留、末尾未压
3) 超很多          squeezed=19 dropped=58 20626→1031，剩 3 条
4) 配对完整        calls=1 results=1 True
6) 只压不丢        squeezed=5 dropped=0 12156→2221 含标记=True
7) 入参不被修改    True

接入 Agent.run：history=61 条 ≈60696 tokens → client 收到 10 条 ≈8104 tokens
[ctx] 60696→8098 tokens（压缩 26 条工具结果，丢弃 52 条消息）
```

`Agent` 新增 `max_context_tokens` 字段（默认 24k）；`run()` 在 `_start` 之前调用 `fit()`，
未超预算时原样返回，旧路径行为不变。

故意没做：**不摘要**（把早期对话折叠成一段总结要多一次模型调用，留到以后）、**不按模型窗口自适应**（24k 是固定值）、**单轮内不压缩**（只在任务入口压，任务中途工具结果继续增长）。

### 3.14 权限层：已撤掉，等待重新设计

这一节记录的不是一个功能，而是一次**撤回**——以及为什么撤。

**做了什么**：曾经有过 `agentlab/policy.py`（117 行），后来压成 `fs.py` 里的 `PathRules`，
再后来整个删掉。默认黑名单是 `.env` / `.env.*` / `log/` / `secrets/` / `*.pem` / `*.key`，
读写遍历全挡，且实测能挡住 `read_file docs/../log/a.log` 这类 `..` 绕过。

**为什么撤**：

1. **层级错位**。它自称"策略"，实际是一个 30 行的路径匹配函数。为了显得像个中枢，
   它被迫背了三种不同层级的东西：禁整个工具（`denied_tools`）、猜哪个参数是路径
   （`path_arg="path"`）、把路径规范成可比较形式（需要 `root`，它拿不到）。
2. **猜参数会静默失效**。`args.get("path", ".")` 对 5 个 fs 工具成立，加 `shell`
   （参数叫 `command`）那天拿到 `"."`，返回"放行"——不报错、不日志、测试发现不了。
3. **规范化它做不了**。`docs/../log/a.log` 折叠前前缀是 `docs/`，前缀规则不命中；
   折叠只有 `_Workspace` 能做（它知道 `root`）。这一点逼出了"强制点必须跟着真实路径走"，
   也顺便证明了这个模块站错了层。
4. **部署形态变了**。采用本地单用户终端，一个进程、一个会话，用户可以随时介入。
   这时候"硬隔离"不是最要紧的，**可解释的审批**才是——模型要读 `.env` 时问一句
   "允许吗？"，比一份谁也不知道的黑名单更符合这个形态。

**现在的状态**：`_Workspace` 只保留越界检查（`resolve()` 之后必须在根目录内，
软链接逃逸也拦）。这是**功能边界**，不是权限边界——它回答"这个路径指的文件在不在工作区里"，
不回答"该不该让模型碰"。没有黑名单，没有 `guard` 钩子，registry 六道守门里也没有权限这层。

**撤掉的代价，说清楚**：

- 模型会再读到 `.env`（真凭据会进 prompt、进日志）；
- 会再 `grep log/` 读到别的会话的对话——即下面第 7 节那条已知问题重新变为未解决。

这两个都是真实的暴露面，不是理论风险。之所以现在能接受：工作区就是本机自己的仓库，
且这版只在本人机器上跑；一旦要给别人用（或接 MCP / 远程工具），这条必须补上。

**重新设计时的方向**（讨论过，未定）：

- 审批挂在**工具自己**身上：`await self._ws.approve("read_file", path)`，
  回调由 CLI 注入（读 stdin），库只负责 `await`。工具 `run()` 本来就是 async，不用改 registry。
- 规则形态先只想清一件事：是"禁止列表"（黑名单）还是"只读沙箱"（`--sandbox read-only`
  那种 allow 模式）。两者语义不同，混在一起就是下一个 `path_arg`。
- 如果将来真需要"禁整个工具"，再加一个只认工具名的 registry 钩子——那个是干净的，
  因为它不需要猜参数，也不需要规范化路径。

教训一句话：**一个东西如果只是"字符串匹配"，就别给它起一个暗示"决策中心"的名字。**
名字和能力的落差，比代码本身难看得多。

---

### 3.15 `cli.py`（终端客户端，现 616 行；会话接线见 3.19）

一句话职责：**把前七个文件交到人手里**——装配客户端与工具、跑 REPL、把结果画出来。不做路由、不做鉴权、不做 Web。

三个关键决定：

| 决定 | 为什么 |
|---|---|
| **每个任务重建一次 `AsyncClient`** | `asyncio.run()` 每次新建 event loop，而 `httpx.AsyncClient` 绑定 loop。要么把整个 REPL 塞进一个 loop（输入就得走线程），要么每次重建（代价是重连一次 TCP）。选后者：一行 `asyncio.run` 换来 Ctrl-C 干净中断 |
| **失败那一轮不写历史** | 中断/报错那一轮的半截对话（user + 可能的工具结果）留在历史里，下一轮模型会看到一个"说过但没做完"的任务，反而误导 |
| **轨迹只画本轮** | 用"最后一条 user 消息"切分，而不是按长度切——`Agent.run` 入场会压缩历史，返回的 messages 可能比传进去的短，按长度切会错位 |

顺手验证的两件事：

- 模型**会自作主张建文件**。第一次跑"记住我叫阿飞"，它直接在工作区写了个 `MEMORY.md`——所以默认 system prompt 里加了一句"不要顺手新建记忆/笔记/TODO 文件，真要落盘先问一句"，复跑改成先问。
- `-C /tmp` 实测暴露了 `fs.py` 的一个老问题：`list_files` 碰到无权限子目录（`/tmp/systemd-private-*` 那种 0700）会**整条命令失败**（`读目录失败：（Permission denied）`），只回 26 个字符。已改为跳过该目录继续列（`collect()` 里 catch `PermissionError`），复跑同一调用返回 6459 字符。

真实输出（`agentlab "读一下 README.md 的前 3 行，用一句话概括"`）：

```
README.md 前 3 行是：# MyAgent、空行，以及一句引用语……

  ↳ read_file {"path": "README.md", "limit": 3} → 成功 · 94 字符

2 步 · in 2450 / out 119 · 缓存 2048 · 1434ms · deepseek-flash
```

多轮（历史确实接上了）：

```
› 记住数字 42，只回一个字：好
好
1 步 · in 1162 / out 50 · 缓存 896 · 1006ms · deepseek-flash
› 我刚才让你记的数字是多少？只回那个数字
42
1 步 · in 1178 / out 118 · 缓存 1024 · 1589ms · deepseek-flash
```

三条错误路径都不崩（日志里没有 traceback）：

```
步数用尽：达到最大步数 1，模型仍在调用工具（--max-steps 可调）
鉴权失败：缺少 AGENTLAB_API_KEY：复制 .env.example 为 .env 并填入 key
工作区不存在或不是目录：/nope          # 退出码 2
```

已知缺口：

- ~~**历史不落盘**~~ ✅ 3.19：`cli.py` 已接线 `SessionStore`（`--resume` / `--session` / `:sessions`），进程退出后历史还在。形态仍按 goal-and-design 4.14：JSONL、只追加、`cli.py` 只持句柄。
- Ctrl-C 的"只中断不退出"只在 `timeout -s INT` + 管道下验到"打印提示、没有 traceback"；**真终端里"中断后回到原会话继续聊"没有稳定复现**，下一轮用 pty 或手工验证再补。

### 3.16 `tools/builtin/shell.py`（现 277 行）：命令执行 + 审批 + 沙箱

一句话职责：**把一条任意命令跑起来，跑之前先保证有人看着、跑的时候关在沙箱里**。fs 工具的参数语义固定（`path`、`pattern`）能用代码约束，shell 的能力等于整个系统，所以它的边界不靠检查命令字符串，而靠三层：

| 层 | 手段 | 何时生效 |
|---|---|---|
| 策略 | `command_policy.decide()`：内置危险正则（sudo / `rm -rf /` / mkfs / dd 写块设备 / `curl \| sh` / chmod -R 777 /）永远拒；用户规则 `allow` 免审批、`forbidden` 直拒 | 每条命令执行前（3.27 起） |
| 审批 | `Approver` 回调由 CLI 注入：完整命令 + 工作目录打给人看，读 y/N；无回调 / 非 TTY 一律拒绝（fail-closed），审批异常按拒绝处理 | `prompt` 档 |
| 沙箱 | `build_sandbox_argv()` 把命令包进 bwrap（`--unshare-all` + 根只读 + tmpfs /tmp + 断网），工作区按档位可写；缺 bwrap fail-closed；`danger-full-access` 裸跑 | 真正执行时（3.28 起） |

执行细节：`start_new_session=True` 开新进程组，超时 `killpg` 连子孙一起杀（只 `kill` 会留下 `sleep 99` 这种孤儿占着管道）；stdout/stderr 分开标记、退出码写头部、负退出码注明信号；超长走 `truncate_output`（16k，head_ratio 0.3——命令报错结论在末尾）。`tool_timeout_s` 覆写 3600 秒：基类默认 30 秒会把"人看命令想几秒"算成工具超时；命令能跑多久由 `timeout_s` 参数管（默认 60，上限 600）。`Workspace` 抽象也在此轮从 fs.py 抽出（`tools/workspace.py`）。

历史沿革（详见变更记录 2026-11-28 / 12-03 / 12-04 / 12-07）：审批先于策略落地（y/N 全部问）；6 条危险模式正则最初写在 shell.py 里，M8 并入 `command_policy.py`（职责是"判"，不执行）；M9 起 `create_subprocess_shell` 改为 `create_subprocess_exec`（argv 由 sandbox 拼装，不套壳）。

### 3.17 `tools/builtin/fetch.py`（249 行）：GET 一个 URL 拿文本

四条边界写在文件头：**不审批**（无本机副作用，和 read_file 同级）、**每次新建连接**（不带 cookie / Authorization，不带跨任务状态）、**协议白名单只放 http/https**（`file://` 能读工作区外任意文件，必须在这个工具里拦）、**内网拦截**（2026-12-15 加：只放行公网地址，防 SSRF）。

实现要点：**先限字节再限字符**——`aiter_bytes()` 逐块累计到 512 KB 立即停读，不等 `response.text` 把整页读进内存；再 `truncate_output` 到 12k（head_ratio 0.6，网页结论在开头）。二进制按 content-type 拒收并给出"用 shell 落盘"的下一步；4xx/5xx 回 `is_error=True` 但正文照给——服务端说明本身就是模型要的答案。

当时的已知缺口：network policy 已补（2026-12-15，见 12-15 变更日志）；不防蓄意 DNS rebinding（要自建 transport 钉死 IP）。

### 3.18 `agentlab/session.py` 重写（307 行）：会话落盘

一句话：`Session` 仍是纯数据（id + 消息 + 追加/裁剪，不碰磁盘），新增 `SessionStore` 负责"放哪儿"——一个会话一个 JSONL，一条消息一行，只追加。它接管了 Web 时代那个同名类的位置（LRU 表 + 全局锁已按 4.14 的约定删掉，名字留下：这里确实就是个"存会话的仓库"）。

存储格式（每行带 `type`，以后加 `approval` / `snapshot` 不迁移老文件）：

```
{"type":"message","ts":1764556800.12,"message":{"role":"tool","blocks":[
  {"type":"tool_result","tool_call_id":"c1","content":"README 内容……","is_error":true}]}}
```

四个决定与代价：

| 决定 | 理由 | 代价 |
|---|---|---|
| 自己定 `{role, blocks}`，不写 OpenAI wire shape | 协议里 `role="tool"` 没有 `is_error`，照抄会丢掉"这个工具失败过"（UI 恢复后显示成成功） | 转换只在 `session.py` 里，多 40 行 |
| 坏行跳过、记 warning，不整体失败 | 进程被 kill 时最后一行大概率是半截 JSON，这是常态 | 静默丢一点尾部内容（有日志） |
| 未知 `type` 跳过整行、未知内容块跳过一块 | 新旧版本互读不炸（R4 的兑现） | 跨版本时部分内容被忽略 |
| 会话 id 白名单 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` | id 会拼成文件名，`--resume ../../etc/passwd` 不能逃出目录 | 不能拿中文/时间戳当 id |

另外两处：`save()` **先写盘再更新内存**（写失败就抛，内存不留"屏幕上有、重启没有"的历史），一次 run 的消息拼成一次 `write`；写入前过 `strip_unencodable`，否则代理字符会让 `fh.write` 抛 `UnicodeEncodeError`（3.x 那个老坑的落盘版本）。

`SessionStore` 的 API：`open(id)`（读回，不存在返回空会话且**不建文件**）、`save(session, *msgs)`（为什么不是只传 `session`：store 若自己记"已写到第几条"，`trim()` 从头删消息就得跟着改游标，漏改一次就重写或漏写），`ids()`、`latest()`（按 mtime）。空会话不落盘是为了让 `--resume` 不带 id 时不会翻到空壳。

命名规则（本文件内）：转换函数一律 `源_to_目标`——`_block_to_record` / `_message_to_record` / `_record_to_block` / `_record_to_message`。目标叫 record（文件里的一行），不叫 dict：dict 是实现细节。`llm/openai_compat.py` 的 `encode_messages` / `encode_tools` / `decode_response` 保持原样，理由见 3.5 的命名决策（模块名已经把目标说清了，且是包外可见的 API）。

验证（`/tmp/verify_session.py`，10 组）：

```
=== 2. 追加一轮 ===
文件行数 = 3
{"type": "message", "ts": 1796052369.05, "message": {"role": "user", "blocks": [{"type": "text", "text": "看看 README"}]}}
{"type": "message", "ts": 1796052369.05, "message": {"role": "assistant", "blocks": [{"type": "text", "text": "我先读一下"}, {"type": "tool_call", "id": "c1", ...}]}}
{"type": "message", "ts": 1796052369.05, "message": {"role": "tool", "blocks": [{"type": "tool_result", "tool_call_id": "c1", "content": "README 内容……", "is_error": true}]}}

=== 3. 读回 ===
条数 = 3 | 与内存逐条相等 = True
is_error 读回 = True
=== 4. 跨进程读回（模拟重启）===
另一个进程读到 3 条；最后一条角色: tool
最后一条正文: README 内容……
=== 5. 非法 id ===
拒绝 '../etc/passwd' / '.hidden' / 'a/b' / '' / 65 个 x
=== 6. 坏行与未知类型 ===
跳过 broken.jsonl 的坏行：Unterminated string starting at: line 1 column 26
跳过 broken.jsonl 的坏行：未知记录类型 'approval'
读回 = 1 条 | 第一条 = 好的
=== 7. 读回时裁剪 ===
写入 10 条（上限 5）→ 读回 4 条；system 保留 = True | 孤立 tool = 0
读回的角色序列 = ['system', 'user', 'assistant', 'tool']
=== 8. ids / latest ===
ids = ['zzz', 'trim', 'broken', '20261130-120000'] | latest = zzz
=== 9. 代理字符 ===
读回 = '你好世界'
```

CLI 回归（`session.py` 换了实现，`cli.py` 尚未接线，行为应保持不变）：

```
$ agentlab -C /tmp/e2e/project "用一句话说明当前目录有几个文件，分别是什么"
  ↳ list_files {"path": ".", "depth": 1}   ✓ 24 字符
  ↳ read_file {"path": "project_summary.md", "limit": 40}  ✓ 60 字符
当前目录只有 1 个文件，就是 project_summary.md。……
3 步 · in 5283 / out 206 · 缓存 4608 · 3959ms · deepseek-flash
```

静态检查：ruff 全过，mypy 19 个源文件无问题。

故意没做：文件锁（单进程串行）、加密（和终端回滚缓冲同级）、`fsync`（进程崩了数据仍在页缓存里，只有断电才丢）、自动清理旧会话（等 `--resume` 用起来再说）、把 `system` 单独存一条（它就是普通消息，`trim` 已保证不丢）。

### 3.19 `cli.py` 接线会话落盘（429→616 行）：`--resume` / `--session` / `--list-sessions` / `:sessions`

一句话：`cli.py` 不再自己造 `Session(id="local")`，改成启动时向 `SessionStore` 要一个会话，每轮用 `store.save(session, *这一轮的新消息)` 落盘。`:q` 不再丢历史。

六个决定：

1. **两个参数，不是 `--resume [id]`**：`nargs="?"` 会把 `agentlab --resume "跑个测试"` 里的任务当成 id 吃掉——实测踩到，`prompt` 变 `None`、程序报"非法 id"。于是 `--resume` 只当开关（接最近一个），"用这个 id" 交给 `--session <id>`；两个同时给出，argparse 直接 `parser.error`（顺带打用法，退出码 2）。
2. **`--session <id>` 有就接、没有就开**：一个参数覆盖两种意图，用户不用记"该 open 还是 new"。但不静默——新建时打印 `会话 xxx（新建，…）`，否则用户分不清"接上了空历史"和"刚开了一个"。
3. **`--resume` 而一个会话都没有 → 报错退出（码 2）**，不顺手开一个空的：那样用户会以为历史还在。
4. **`--resume` / `:reset` 都不删文件**：存储只追加，删文件等于把"可回退"丢掉。`:reset` 换成新 id，旧的留着 `--resume` 回去。
5. **会话 id = `YYYYMMDD-HHMMSS`**：可读、可排序、能敲进 `--session`（uuid 两头不占）；同一秒撞车加 `-2`。旧的 `SESSION_ID = "local"` 删掉，换成 `_new_session_id(store)`（要 `store` 是因为得先问磁盘这个名有没有被占）。
6. **`--list-sessions` 在进入会话之前处理**：会话 id 是给 `--session` 用的参数，却只能在 REPL 里用 `:sessions` 看到，那就成了"先开门才能拿钥匙"。加一个只列表、列完退出（退出码 0）的参数；与任务 / `--resume` / `--session` 同用直接 `parser.error`。

命名上两处按 review 收紧：`_open_session` → `_resolve_session`（它不一定"打开"什么，不给参数时是新建、`--resume` 时是查最近，"确定用哪个"才准确），返回值从裸 `tuple[Session, str]` 改成 `_ResolvedSession(session, notice)`，调用方写 `resolved_session.session` 而不是 `opened[0]`；`_run` 里的 `last_user` / `fresh` → `last_user_index` / `turn_messages`（前者是下标不是消息，后者是"这一轮的消息"，`fresh` 什么也没说）。

会话说明（`会话 xxx · 接上 N 条历史`）由 `_resolve_session` **返回字符串**、由调用方打印：REPL 要把它排在欢迎横幅之后（否则屏幕第一行是个没解释过的 id），单发模式没有横幅。"说什么"与"什么时候说"分开，两种顺序都对。

落盘失败（`OSError`）只提示一句、继续渲染答案：store 的顺序是"先写盘、成功才更新内存"，失败时磁盘和内存都没有这一轮——两边一致，只是这轮丢了。

新增 REPL 命令：

| 命令 / 参数 | 行为 |
|---|---|
| `agentlab --list-sessions`（`-l`） | 启动前就能列会话，列完退出，不进 REPL。会话 id 是给 `--session` 用的，所以必须能在启动前看到——否则想接指定 id 得先进 REPL 敲 `:sessions` 再退出。与任务 / `--resume` / `--session` 同用时 `parser.error`（两件事，"列完还干不干"没有直观答案） |
| `:sessions` | 列出磁盘上的会话（最近在前），`*` 标出当前。条数用 `store.open()` 读回再数，所以显示的是"下次 `--resume` 真能接上多少条"，不是文件行数 |
| `:reset` | 换一个新 id 的会话，旧的留在磁盘 |
| `:q` | 打印 `再见 · 会话 xxx 已落盘` |

验证（`AGENTLAB_SESSIONS` 指到临时目录，避免污染 `~/.agentlab`）：

- **单发一轮落盘**：写入 `20261201-003120.jsonl`，两行（user + assistant）。
- **换进程 `--resume` 接上**：新进程读到 `会话 20261201-003120 · 接上 2 条历史`，问"我刚才让你记住的暗号是什么"答出「蓝色海豚」——模型本身没有跨会话记忆，答对即证明历史来自文件。
- **`--session demo` 两次**：第一次打印 `会话 demo（新建，…）`，第二次 `会话 demo · 接上 2 条历史` 并答出上一轮的数字。
- **三条错误路径**：空目录 `--resume` → `还没有任何会话可以续`（exit 2）；`--session '../../etc/passwd'` → `非法会话 id：…（白名单）`（exit 2）；`--resume --session demo` → `error: --resume 与 --session 不能同时使用`（exit 2）。
- **REPL 命令**（管道喂 stdin）：横幅 → 会话说明 → `:sessions` 列表（当前行带 `*`，空会话不出现在列表里，因为不落盘）→ `:reset` 换新 id → `:q` 打印会话 id 已落盘。
- 静态检查：ruff 全过，mypy 19 个源文件无问题。

没做：`--session` 与 `--resume` 之外的"会话管理"子命令（改名/删除/搜索）；`~/.agentlab/sessions` 的容量上限；`SessionStore` 的分页（本地单用户量级够用，真要快得让它缓存元信息）。

### 3.20 `ledger.py`（284 行，3.22 后 339 行）：运行账本 —— 一次运行一行，能汇总

解决的问题：一次运行的账（几步 / token / 缓存 / 耗时 / 成没成）以前只在结尾打一行，
进程一退就没了。`:sessions` 能看出聊过什么，看不出花了多少；跨天汇总无从查起。

**为什么排在测试前面**：`progress` 第 5 节把「测试」列为第 2 项，但 `working-agreement` §4 写着
「仓库不写 pytest 用例」，两句直接冲突。按约定 §5 先把冲突摆出来：这一轮选可观测性（它是
新文件 + 新功能），测试那项等使用者定调。**3.21 定调**：不写自动化测试，使用者自己用 CLI 手测。

命名（3.21 按 review 改）：文件 `runs.py` → `ledger.py`，类 `RunLog` → `RunLedger`，落盘
`~/.agentlab/runs.jsonl` → `ledger.jsonl`，环境变量 `AGENTLAB_RUNS` → `AGENTLAB_LEDGER`。
理由：`runs.py` 念出来像「跑了几次」的复数名词，实际存的是**账**；`ledger` 一次说清"一本
能查的账"，和 `session.py`（会话）、`context.py`（上下文）一样是领域词。类名跟着文件走，
否则 `from .ledger import RunLog` 又要读者猜一次。

四个决定：

1. **只记 token，不记钱**：价格表会变、会有折扣、会按模型不同，把单价写进代码，账本迟早
   开始撒谎。记原始数字，乘多少由看的人决定。
2. **失败也记，且 token 记 0**：钱在失败前就花掉了（步数用尽、第 3 步鉴权挂），只记成功
   看不见「哪种失败最贵」。异常路径没有 `Completion`，`Usage` 确实拿不回来——所以汇总里的
   token 是**下限**，这条写进模块 docstring，而不是装作准确。
3. **`stop_reason` 一个字段装两种含义**：成功是 `StopReason`，失败是异常类名，靠 `success` 区分。
   拆成两个字段的话，按「怎么结束的」分组前还得先判一次 `success`。
4. **扁平 JSON，字段名写全**（3.22 按 review 改，原先是 `in`/`out`/`ms`/`ok` 这类短名）：
   `{"type":"run","session_id":"…","step_count":2,"stop_reason":"end_turn","success":true,…}`。
   `grep '"success": false'` 一下捞出所有失败；缩写名读的人得先猜，省几个字符不值。

接口（3.22 改过命名，这里是新名字）：`RunLedger.append_result(result, session_id=…, prompt=…,
elapsed_ms=…)`（成功）、`append_error(error, …, step_count=…)`（失败，`step_count` 由调用方给
——`StepLimitError` 自带 `.steps`，别的异常没有，用 `getattr` 猜会把真 0 和假 0 混在一起）、
`append(record)` / `records()` / `records_of_session(session_id)` / `summary()` /
`summary_of_session(session_id)`。汇总本身是纯函数 `_records_to_summary()`，所以「数算得对不对」
可以不碰磁盘直接验。

验证（`AGENTLAB_LEDGER=/tmp/agv-ledger.jsonl`，含**两次**真实调用，改名前一次、改名后一次）：

- 真跑一条任务（`list_files` 看目录），改名前 `in 2252 / out 111 / cached 1024`，改名后
  `in 2253 / out 86 / cached 1918`（同一进程内第二次跑，前缀缓存命中率自然更高）；
  `append_result` 落一行，文件内容与 `AgentResult` 对得上。
- 造一条失败记录（`StepLimitError`，10 步、88s）：`success=false`、`stop_reason=StepLimitError`、
  token 全 0。
- `summary()` 全量（改名后那次）：`run_count=3 success_count=2 failure_count=1 step_count=14
  in=4506 out=172 cached=3836`，`cache_hit_rate=85.1%`、`average_steps=4.7`、
  `average_elapsed_ms=30374`；`summary_of_session("demo")` 只算 2 条。
- 空账本、`_records_to_summary([])` 都不抛异常，返回全 0。
- 往文件尾追加半截 JSON（模拟被 kill）：`[ledger] 跳过坏行：Expecting ':' delimiter`，其余 3 条照常读出。
- 静态检查：ruff 全过，mypy 20 个源文件无问题。

没做：~~CLI 接线~~（3.21 已接）；按天/按模型的聚合维度；
定价与预算告警；账本轮转（文件只增不减，先按「本地单用户一天几条」的规模接受）。

### 3.21 `cli.py` 接线账本（616→720 行）：`_run` 记一笔 + `--stats`

3.20 只做了数据层：一条 run 一行、能汇总，但没人往文件里写，也没人读。这一轮把它接上，
两处入口、一个退出参数。

**记在哪一层**：`_run`，不是 `loop` 也不是 `_ask`。`loop` 是库，不该知道 `~/.agentlab/`
在哪（和 `events.py` 的分工一模一样：`loop` 只发事件，画屏幕的是订阅者）。`_run` 恰好是
"一次 run 的边界"——入口明确、异常在这里收口，成功和失败都落在这个函数里。

七个决定：

1. **成功：抄 `AgentResult` 记一条**。`result.usage` 已经是各轮之和，
   `result.steps` 是真实步数，再遍历 messages 重算就有了第二份账，迟早对不上。
2. **失败：四个分支只记下 `error` 与步数，不 return，汇到同一个记账块**。打印文案留在各自
   的 `except` 里（步数用尽要给 `--max-steps` 建议、鉴权要带 key 提示、`LLMError` 要打类名），
   收进一个 dispatch 会把文案和分派逻辑埋一起。3.23 之后连"写账"那一层也合并了：
   记账只有一处，成功失败只差调 `append_result` 还是 `append_error`。
3. **中断不记**：`KeyboardInterrupt` / `CancelledError` 是用户主动取消，不是这次 run 的结论；
   REPL 里按得频繁，记进来账本就成噪声了。这一点写进 `_run` 的注释，免得下次有人"顺手补齐"。
4. **`step_count` 由调用方给**：只有 `StepLimitError` 自带真值（`exc.steps`），其余分支确实
   不知道走了几步。记账块里用 `getattr` 猜会把"第 0 步就挂"和"跑了 5 步拿不到数"
   混成同一个 0——和 `_error_to_record` 拒绝 `getattr` 是同一条理由。
5. **先记账再 `_render`**：渲染只是往终端打。若 stdout 是管道且 `_render` 中途 BrokenPipe，
   这笔账仍然成立——账记的是"这次运行花了多少"，不依赖有没有打出来。
6. **落账失败只提示**：记账块外面一层 `try/except OSError` 打一行红字，和下面 `store.save`
   同口径。磁盘满、`HOME` 只读都不该毁掉这一轮已经拿到的回答。
7. **`--stats` 在开会话之前处理**：它连 `SessionStore` 都不需要（账按运行记，不按进程记），
   和 `--list-sessions` 一样属于"看完就退出"。与任务 / `--resume` / `--list-sessions` 同用
   一律 `parser.error`（"先打旧的还是记完这一笔再打"两种都能解释）；3.22 起允许配
   `--session`（意思明确：只看这个会话）。

`_print_stats` 只排版不算数：聚合全在 `RunSummary`。空账本打"账本还是空的（路径）"而不是
一串 0（`0 次运行 · 平均 0 步` 看着像坏了）；有失败时补一行"失败的运行没有 token 数据，
上面的合计是下限"——失败路径没有 `Completion`，那几个 0 是"不知道"，不是"没花"。

验证（`AGENTLAB_LEDGER=/tmp/agv-cli/l.jsonl`，全部走真实进程 + 真实模型）：

- 空账本 `--stats`：`账本还是空的（/tmp/agv-cli/l.jsonl）：跑一条任务就会记一笔`，exit 0。
- 真跑一条任务（`list_files` 数 .py 文件）：终端账 `3 步 · in 5609 / out 267 · 缓存 4992 ·
  2743ms`，账本里那一行与它逐字段一致（`step_count=3 input_tokens=5609 … elapsed_ms=2743`）。
- `--stats` 打 `1 次运行 · 成功 1 / 失败 0`、`命中 89%`、`平均 2743ms`。
- 失败路径（`--max-steps 1` 而任务需要两次工具）：终端"步数用尽"，账本落
  `{"stop_reason":"StepLimitError","success":false,"step_count":1,…}`；`--stats` 出现"合计是下限"。
- 账本写到 `/proc/nope/l.jsonl`（必然失败）：`运行账落盘失败：[Errno 2] …`，回答照常打印，
  exit 0——附属品坏了不带走主流程。
- `--stats "跑个测试"`：`error: --stats 不能和任务 / --resume / --list-sessions 一起用`，exit 2。
- 静态检查：ruff + mypy 20 个源文件全绿。

没做：`--stats` 的时间窗（`--since 7d`）与会话过滤；`ledger.py` 的按天/按模型聚合；
账本轮转（文件只增不减，本地单用户量级先接受）。

### 3.22 按 review 改命名（ledger 284→339、cli 720→734、openai_compat 357→375）

一轮 review 六条：五条命名、一条设计。全部落地。

**① 一个会话一个账本文件？——不做。** 账本最常被问的是"这段日子一共花了多少"，那是**跨会话**
的问题；拆成 `ledger/<session_id>.jsonl` 之后回答它要扫整个目录、逐个打开。会话 id 因此是
**一行里的一列**，按会话看只是加个筛选：`records_of_session(session_id)` /
`summary_of_session(session_id)`，CLI 侧 `agentlab --stats --session ID`。数据只有一份，不存在
两份账对不上的情况。拆文件唯一的好处是"删会话时顺手删账"，那是隐私需求，现在没有。

**② `ok` → `success`。** 字段、JSON 键、docstring 一起改；`ok` 是黑话缩写。

**③ 转换函数一律模块级 `_源_to_目标`，`RunRecord.from_result` / `from_error` 删掉。**
现在是 `_agent_result_to_record` / `_error_to_record` / `_record_to_json_line` /
`_json_line_to_record` / `_records_to_summary`。cli 不再自己拼记录，改调
`ledger.append_result(...)` / `append_error(...)`——转换留在 ledger 里，cli 只调用。

**④ `wire` 删掉；名字里的词不许重复（第二次 review）。** 先是 `messages_to_wire` →
`messages_to_request_messages`，review 又说"有点重复含义"——"messages" 说了两遍，读的人得先
看一眼才知道哪个是源——再改成 `messages_to_openai` / `tools_to_openai` /
`openai_to_completion`；`_wire_to_usage` → `_openai_to_usage`（`usage_to_usage` 同样是重复，
干脆让它收整份响应，「源」和 `openai_to_completion` 是同一个）。规则：跨协议的一端用协议名、
只出现一次，方向交给 `_to_`；`wire` 那种"线上格式"的私有行话也不许当名字。

**⑤ 缩写变量全清。** `_run_to_line` → `_record_to_json_line`（"`run` 是什么意思？`line` 又是
什么意思？"）；`fh` → `file_handle`、`raw` → `line_value`、`exc` → `error`、`found` →
`collected`、`_clip_prompt` → `_truncate_prompt`。JSON 字段名跟着写全（`in`/`out`/`cached`/
`ms`/`ts`/`stop`/`session` → `input_tokens`/`output_tokens`/`cached_input_tokens`/`elapsed_ms`/
`started_at`/`stop_reason`/`session_id`），一行从 83 字符涨到约 200——换"不查文档也读得懂"。

**⑥ 函数名要体现过滤。** `records()` 拆成 `records()`（全部）与 `records_of_session(session_id)`，
`summary()` / `summary_of_session(session_id)` 同理；内部 `_read_records(session_id=…)` 只读一次
文件，公开入口两个名字，不把两种语义塞进一个名字。

**约束已写进 `docs/working-agreement.md` 第 10 节**（`success` 不用 `ok`、`_源_to_目标`、禁缩写、
函数名体现行为、不用私有术语当名字），以后直接照做。

验证（`AGENTLAB_LEDGER=/tmp/agv2/l.jsonl`，真实进程 + 真实模型）：

- 真跑一条：`2 步 · in 3539 / out 345 · 缓存 3072 · 3347ms`；账本一行
  `{"type":"run","session_id":"20261201-212443","step_count":2,"stop_reason":"end_turn",
  "success":true,"input_tokens":3539,"output_tokens":345,"cached_input_tokens":3072,"elapsed_ms":3347}`，
  与终端账逐字段一致。
- `--stats`：`1 次运行 · 成功 1 / 失败 0 · /tmp/agv2/l.jsonl`、`命中 87%`、`平均 3347ms`。
- `--stats --session 20261201-212443`：`1 次运行 · 成功 1 / 失败 0 · 会话 20261201-212443`。
- `--stats --session 20990101-000000`：`会话 20990101-000000 在账本里还没有记录（…）`，exit 0。
- 失败路径（`--max-steps 1`）：`{"step_count":1,"stop_reason":"StepLimitError","success":false,…}`，
  汇总出现"合计是下限"。
- 旧格式行（改名前写的）：`[ledger] 跳过旧格式行：缺少字段 'session_id'`，其余 2 条正常汇总。
- 互斥：`--stats "x"` → `error: --stats 不能和任务 / --resume / --list-sessions 一起用（可以配
  --session）`，exit 2；`--stats --session` 允许。
- 账本写到 `/proc/nope/l.jsonl`：`运行账本落盘失败：[Errno 2] …`，回答照常，exit 0。
- openai_compat 改名后真实请求走通（上面第一条就是它跑的）；ruff + mypy 20 文件全绿。

没做：`raw` / `fn` / `msg` / `out` 这类既有缩写仍在 `openai_compat.py` 内部（本轮只改了它对外
暴露的四个函数名），要清得单开一轮。

### 3.23 记账只剩一处：删掉 `_note_failure`（cli 734→716）

**问题**：成功是 `ledger.append_result(...)` 一行，失败却要先 `_note_failure(...)` 再转进
`append_error`。两个入口形状不一样，读的人得先跳一层才知道账是怎么写的；`cli` 与 `ledger`
之间明明只该有一次对话。

**当初为什么包一层**：四个失败分支共享"算耗时 + 写账 + `OSError` 打红字"这六行。包起来省
`4×6` 行，代价是成功路径和失败路径长得不一样——而它们本来就是同一件事的两个结论。

**改法：失败分支不 return，把原因交给同一个记账块。**

```python
    result: AgentResult | None = None
    error: BaseException | None = None
    step_count = 0
    try:
        result = asyncio.run(_ask(...))
    except StepLimitError as exc:
        console.print(...)                  # 打印留在各自分支：文案与错误类型耦合
        error, step_count = exc, exc.steps  # 只有这一支知道真实步数
    except AuthError as exc:
        ...
        error = exc
    ...
    try:
        if result is not None:
            ledger.append_result(result, ...)
        elif error is not None:
            ledger.append_error(error, ..., step_count=step_count)
    except OSError as write_error:
        console.print(f"[red]运行账本落盘失败[/]：{write_error}")

    if result is None:
        return  # 失败出口：上面某一支已打印过原因，历史保持原样
```

- `try/except OSError` 现在**只有一处**——3.21 当时说的是"成功和失败路径各自 try"，现在是同一处。
- `if result is None: return` 是真实出口，不是给类型检查器看的死分支：异常分支都不 return，
  汇到这里才结束。
- 打印仍然分散在各自的 `except` 里，所以没有变成 dispatch：`--max-steps` 建议、key 提示、
  `LLMError` 打类名，各自贴着触发它的异常。
- 顺带把 `store.save` / `_render` 挪到记账之后。行为不变：账记的是"这次运行花了多少"，与
  历史存没存住无关；渲染仍在最后，`BrokenPipe` 丢不掉账。

**验证**（`AGENTLAB_LEDGER=/tmp/agv3/l.jsonl`，真进程 + 真模型）：

- 成功：`1 步 · in 1651 / out 7 · 缓存 0 · 799ms`，账本 `"step_count": 1, "stop_reason": "end_turn", "success": true`。
- `--max-steps 1`：账本 `"step_count": 1, "stop_reason": "StepLimitError", "success": false`（步数仍是真值）。
- `AGENTLAB_API_KEY=bad-key`：账本 `"step_count": 0, "stop_reason": "AuthError", "success": false`。
- Ctrl-C（`timeout -s INT 5`）：打"已中断"，账本行数 **3 → 3**，中断仍不记账。
- `AGENTLAB_LEDGER=/proc/nope/l.jsonl --max-steps 1`：打「步数用尽」+「运行账本落盘失败」，
  exit 0——失败路径的落盘失败同样只提示。
- `--stats` 汇总照旧：`3 次运行 · 成功 1 / 失败 2`、`步数 2（平均 0.7）`、`失败的运行没有 token 数据，上面的合计是下限`。
- `ruff` + `mypy` 20 文件全绿。

### 3.24 大输出落盘：被砍掉的部分还能读回来（新增 `spill.py` 72 行）

**问题**：工具结果进 prompt 前会被砍两次——工具自己按类型砍一次（`shell` 16000、`fetch`
12000），registry 再砍一次（24000）——`context.fit()` 为了塞进预算，最后把早期工具结果压到
**开头 300 字符**。前两次是"少给一点"，第三次是"几乎不给"：模型回头核对长输出里的细节时，
只能重跑一遍命令，token 白花一次。

**做法：不扔，写到工作区里，把路径标在结果最前面。**

```46:64:agentlab/spill.py
    def write(self, text: str, *, label: str = "output") -> str | None:
        """写一份副本，返回相对工作区的路径；写不进去返回 `None`。"""
        path = self.directory / self._name(text, label)
        if path.exists():
            # 名字就是内容哈希，在就说明这份内容已经写过，直接复用（不重写）。
            return path.relative_to(self.root).as_posix()
```

三个决定：

1. **放工作区内**（`<root>/.agentlab/spill/`），不放 `~/.agentlab/`：`read_file` 的沙箱本来
   就能读到它，不用给沙箱开白名单——沙箱多一个例外，比多一个隐藏目录贵。`.agentlab` 同时
   进了 `IGNORE_DIRS`（`list_files` / `grep` 不会淹在副本里），仓库 `.gitignore` 也加了一行。
2. **文件名 = `<工具名>-<内容哈希前 8 位>.txt`**：同一份输出重复落盘只写一次（模型重读同一个
   文件很常见），两次运行也不会互相覆盖。
3. **提示语放最前面**（`_SPILL_NOTE`）：`context.fit()` 压缩时只留开头 300 字符，提示语放
   尾巴上就一起被压没了，模型再也找不到那份副本。

阈值 `DEFAULT_SPILL_CHARS = 2_000`：压缩后只留 300 字符，2000 以下的输出丢了也就一千多字符，
不值得为它多开一个文件。

落盘点只有一处，但有三处调用：`registry._fit`（`read_file` / `grep` 这类工具自己不限长的）、
`shell`、`fetch`（它们在工具内部就先砍）。约定：工具已经砍过并落过盘（`result.truncated` 为
真）时 `_fit` 不再落一次，否则会多出一份只差提示语的副本。`truncate_output` 用 `Protocol`
（`SpillSink`）收落盘方，不直接 import `SpillStore`：`tools/base.py` 至今不 import 文件系统，
这条没破。

**验证**（真进程 + 真模型，`big.txt` 400 行 / 43,490 字符）：

- 单元级：43,490 字符 → 砍到 24k 且首行是路径提示；`context.fit()` 压到 **318 字符**后路径
  仍在；3000 字符（未截断）也落盘；短文不落盘；同内容两次落盘是同一路径。
- 真跑 `read_file offset=1 limit=400`：`6 步 · in 40040 / out 2586 · 17412ms`，工作区出现
  `.agentlab/spill/read_file-8a8975f9.txt`（45,928 字节，全文）；`shell` 那条 3000 字符的输出
  也落了 `shell-9725bf7a.txt`。
- 第二次 run 按提示语里的路径读 `offset=380 limit=21`（第 41,800 字符之后，正是被砍掉的那段）：
  `2 步 · in 3916`，答出第 399 行——没有再读一遍 43k 的原文。
- `list_files .` 只列 `big.txt`，不列 `.agentlab`。
- `ruff` + `mypy` 21 文件全绿。

没做：**副本不自动清理**。文件名是内容哈希，同一份内容第二次落盘不重写，目录不会重复增长；确实要清就删
`.agentlab/`（跟 `~/.agentlab/sessions/` 一样靠人管）。等真出现"工作区里一堆副本"的抱怨
再加按天清理，现在加只是多一条没人用的路径。

### 3.25 目录分包与命名去缩写（2026-12-02 重构）

M6 收官后仓库回到"按层一个文件"的扁平结构，层与层靠文件名前缀区分。到 M7 前做了一次分包，映射见文档头部重命名说明：

| 旧 | 新 | 说明 |
|---|---|---|
| `types.py` / `events.py` / `loop.py` / `context.py` | `core/` 子包 | L0–L4 归一处 |
| `encodable.py` | `core/textutil.py` | 顺带把 `strip_unencodable` / `flatten_and_clip` 两个文本工具合进一个文件 |
| `session.py` / `ledger.py` / `spill.py` | `storage/session.py` / `storage/run_usage.py` / `storage/output_archive.py` | 按 4.11 命名规则：文件名跟着核心类走、宁长勿短 |
| —（新增） | `storage/jsonl.py` | session 与 run_usage 的 JSONL 读写（坏行跳过）抽成共用模块 |
| `cli.py`（720 行） | `cli/` 子包 | 拆成入口（`__init__.py` 参数/`.env`/拼 system prompt）、装配（`assemble.py` 每 run 重建）、交互（`repl.py`）、渲染（`render.py`），加 `__main__.py` 支持 `python -m agentlab` |

原则没变：依赖严格向下，`core` 不知道 `storage` / `cli` 的存在。

### 3.26 M7 流式输出：逐 token 打字机（2026-12-02）

**问题**（原已知问题表第 7 条）：过程能看见了，但模型正文仍整包返回——长回答要等完才一次性出现。

**做法**，四层各加一点：

1. **契约**（`llm/base.py`）：`LLMClient.stream_completion()` 返回 `AsyncIterator[StreamChunk]`；`StreamChunk` 两个字段二选一——`text` 是正文增量，`completion` 是流结束时的完整结果（含 tool_calls 与 usage）。默认实现直接调 `complete()` 只吐一个结束块，**假客户端因此仍只需实现 `complete`**（不破坏"不联网也能跑完整循环"）。
2. **解析**（`llm/openai_compat.py`）：`_StreamAccumulator` 累积分片——text 是字符串拼接，`tool_calls` 按 index 累积（`id`/`name` 只出现在第一块，`arguments` 逐段追加）；`finish_reason` / `usage` 只在最后一个 chunk，由调用方收尾时取。错误分类、usage 解析复用非流式同一套逻辑，只是 payload 加 `stream: True`。
3. **主循环**（`core/agent.py`）：逐块读，非空 `text` 立即发 `TextDelta` 事件；循环结束拿到 `completion` 再走原逻辑。契约保证最后必吐 completion（`assert` 防实现漏了）。
4. **渲染**（`cli/render.py`）：`TextDelta` 直接用 `sys.stdout.write` + `flush` 打原文——**不用 `console.print`**：它会每段加换行，还会把文本里的 `[ ]` 当 rich 标记解析。最终回答不再用 Markdown 重画（重画会重复），只补换行收尾、打账。

取舍：工具轮和收工轮都流，`TextDelta` 带 `step` 以便区分；`assistant_reply` 事件保留（工具轮补一个换行收尾，让"↳ 工具"另起一行）。

### 3.27 M8：AGENTS.md 项目指令 + command_policy 命令审批规则（2026-12-03 / 12-04）

两件事，对齐 codex 的上下文与 execpolicy 语义（当时的设计对照）：

**AGENTS.md**（`assembly/assemble.py` 的 `_load_project_instructions`）：读 `<root>/AGENTS.md`，再叠加 `<root>/AGENTS.override.md`（个人覆盖，不进 git）拼进 system prompt。system prompt 现在是三层：通用规则（写死）→ 项目指令 → 技能目录（3.29）；`--system` 只覆盖第一层，后两层照常追加——它们描述的是"这个项目怎么干活"。

**command_policy**（`tools/command_policy.py`，220 行）：判一条命令 `allow` / `prompt` / `forbidden`，只管"判"，不执行、不做审批交互（那些在 shell.py）。规则文件 `~/.agentlab/command_policy.rules`：

```
decision 前缀token... [@ 原因]
  ? 必须命中的示例
  ! 必须不命中的示例
```

- 前缀按 token 匹配；多规则命中**取最严格者**（codex 语义，forbidden 最重）；
- `@` 之后是 justification，会显示给用户 / 模型；
- 缩进的 `?` / `!` 是自检：加载时验证，不符**抛错**——规则作者的笔误该在启动时暴露，而不是等 agent 真跑一条危险命令才发现规则是坏的；
- 内置 6 条危险正则（sudo、`rm -rf /`、mkfs、dd 写块设备、`curl \| sh`、chmod -R 777 /）从 shell.py 并入，**永远拒、不能被用户规则覆盖**；正则而非前缀是因为 `curl ... | sh` 这类没法用"开头几个词"表达；
- 未命中任何规则默认 `prompt`（问人）；文件不存在等价于空规则；
- `decide()` 返回 `(决策, 原因)`；`--check-policy COMMAND` 离线看一条命令会被怎么判，写完规则自测用。

shell.py 执行前先查策略：`forbidden` 直接拒（带原因）、`allow` 跳过人工审批直接执行、`prompt` 走审批。审批规则每 run 重读一次——文件很小，换来"随手改了 rules 不用重启进程"。

### 3.28 M9 sandbox：shell 命令套 bwrap 物理隔离（2026-12-07）

**问题**：审批和正则不是安全边界（goal-and-design 4.10 已论证：`cat /etc/passwd`、`python -c "..."` 都不经过路径校验，在命令字符串上做正则迟早会漏）。codex「放心让它跑命令」的底气是 OS 级隔离，agentlab 用 bubblewrap 对齐。

**做法**（`tools/sandbox.py`，68 行）：`build_sandbox_argv(command, mode, workspace_root)` 把命令拼成要 spawn 的 argv——只拼不执行，执行是 shell.py 的事。三档模式（codex `SandboxMode`）：

| 档位 | 行为 |
|---|---|
| `read-only` | 整个文件系统只读，工作区也写不了 |
| `workspace-write`（默认） | 工作区可写，其余只读 |
| `danger-full-access` | 不套沙箱裸跑（等价于原来的 `create_subprocess_shell`） |

沙箱 argv：`bwrap --unshare-all --ro-bind / / --tmpfs /tmp --proc /proc --dev /dev [--bind 工作区 工作区] --chdir 工作区 -- /bin/sh -c command`。`--unshare-all` 连网络命名空间一起隔离（断网），`--ro-bind / /` 让整个根只读，`--tmpfs /tmp` 给内存盘（可写但空、退出即失），`--dev` 只给最小设备不暴露真实磁盘。**缺 bwrap 抛 `SandboxUnavailableError`（fail-closed）**：拒绝执行而非裸跑，报错里给出安装提示和 `--sandbox danger-full-access` 的出路。shell 的 `_execute` 同步从 `create_subprocess_shell` 改为 `create_subprocess_exec`（argv 化，不套壳）。

`--sandbox` flag 接进 CLI，`assemble._Options` 透传给 shell 工具。

当时的已知缺陷（当前限制见第 7 节）：断网一刀切无 opt-in 通道、未做 seccomp/landlock、`--ro-bind / /` 只挡写不挡读（沙箱内命令能读 `~/.ssh`）。

### 3.29 M10 skills：项目级技能目录 + 三级披露（2026-12-08）

对齐 codex 的 skills 语义：**技能 = 一个目录，里面一份 `SKILL.md`**（YAML frontmatter 的 `name` / `description` + Markdown 正文）。位置 `<工作区>/.agentlab/skills/<技能名>/SKILL.md`（项目级；用户级留待以后）。

`assembly/skills.py`（104 行）做两件事：`load_skills()` 扫目录解析 frontmatter，`format_skills_catalog()` 把清单拼成 system prompt 的一段。**三级披露**（和 codex 一样）：

1. 名称 + 简介 —— 启动时进 system prompt（目录），供模型判断哪个技能适用；
2. SKILL.md 正文 —— 模型决定用哪个后，用 `read_file` 读（技能在工作区内，天然读得到，不需要特殊注入机制）；
3. references / scripts 等 —— 正文里自己提到、按需读（第一版不做特殊处理）。

两个决定：**手写迷你 frontmatter 解析**（只要两个单行标量字段，为这点引一个 YAML 库不值；`---` 没包好返回空、调用方跳过）；**坏技能跳过只记警告**——一个技能写坏不该让 agent 起不来，`name` 缺省用目录名。

### 3.30 `tools/mcp_client.py`（498 行）：MCP 客户端——JSON-RPC 配对 + 双 transport

一句话：**跟一个 MCP server 说话**——JSON-RPC 2.0 请求/响应配对，架在 stdio（spawn 子进程、逐行 JSON）或 streamable HTTP（POST JSON / SSE）两种 transport 上。它**不知道 agentlab 存在**：不 import 工具协议、不知道工作区、不知道 CLI，所以整个文件可以用一个假 MCP server（python 脚本）离线测通。

| 代码单元 | 行 | 做什么 | 关键取舍 |
|---|---|---|---|
| 常量 | 47-53 | `PROTOCOL_VERSION` / `_ACCEPTED_PROTOCOL_VERSIONS` / `CLIENT_NAME` | 只宣告 2025-03-26；server 回 2025-03-26 或 2024-11-05 都收 |
| `McpStartupError` / `McpToolError` | 61-74 | 两类错误：连接层 vs 单次调用 | 上层按 required / optional 决策跳过还是中止；工具错误回填给模型 |
| `_ConnectionLost` | 82-85 | 内部：transport 报断连，门面按阶段转两类公开异常 | transport 只报事实，不知道调用阶段 |
| `_PendingRequest` / `_build_request` / `_is_response` / `_is_request` | 96-117 | JSON-RPC 帧构造与判定 | 纯函数，不碰 IO |
| `_JsonRpcEngine` | 120-222 | 配对引擎：运行态全在这（pending 簿 / id / writer / `_failure`） | 超时留给调用方；断连后新请求直接拒绝（`_raise_if_failed`） |
| `_make_tool_error` | 224-228 | JSON-RPC error 对象 → `McpToolError` | message 原文照搬给模型 |
| `StdioTransport` | 237-384 | spawn 子进程，stdin/stdout 逐行 JSON | `start_new_session` + killpg 连孙进程杀；三个后台任务各管一件事 |
| `HttpTransport` | 386-531 | streamable HTTP：POST，响应 JSON 或 SSE | outbox 队列 + 串行 POST 保序；通知响应（202/204 空 body）不解析；SSE 拿到配对响应就停 |
| `McpClient` | 424-488 | initialize → tools/list → tools/call | `initialized` 通知不发很多 server 不干活；`isError` 是结果不是异常 |

验证（`/tmp/fake_mcp_server.py` + `/tmp/test_mcp_client.py` + `/tmp/test_mcp_http.py` + `/tmp/test_mcp_extra.py`，全部离线、不联网）：

```
--- 全链路（握手/list/调用/isError） ---
✓ initialize 握手： {'name': 'fake-mcp', 'version': '0.1.0'} 2025-03-26
✓ tools/list： ['crash', 'echo', 'fail']
✓ echo 调用： echo: 你好 MCP
✓ fail 调用（isError 是结果不是异常）： 故意的失败
✓ 全部通过
--- JSON-RPC error → McpToolError ---
预期异常 ✓：McpToolError: tools/call 失败（-32602）：未知工具：nope
--- 命令不存在 → McpStartupError ---
预期异常 ✓：McpStartupError: 找不到命令 'no-such-cmd-xyz'（stdio MCP server）
--- 协议版本不匹配 → McpStartupError ---
预期异常 ✓：McpStartupError: 协议版本不匹配：server 用 '2023-01-01'，我们只支持 ['2024-11-05', '2025-03-26']
--- server 中途退出 → McpStartupError ---
预期异常 ✓：McpStartupError: stdio MCP server 'python3' 连接中断
--- 握手超时 ---
预期异常 ✓：McpStartupError: initialize 握手超时（超过 1 秒）（实际 1.0s）
--- 反向请求 ---
✓ tools/list 正常返回 0 个工具（server 发的 roots/list 被回拒、通知被忽略，不影响主流程）

--- HTTP 纯 JSON 响应 ---
✓ initialize（HTTP）： fake-http
✓ tools/list： ['add']
✓ tools/call： add: 42
--- HTTP SSE 响应（initialize） ---
✓ initialize（HTTP）： fake-http
✓ tools/list： ['add']
✓ tools/call： add: 42
```

静态检查：`ruff check` → `All checks passed!`；`mypy` → `Success: no issues found in 1 source file`。

设计要点：

- **transport 不认识配对层**：接口是 `connect(on_message, on_disconnect) -> send`，连上返回发送函数、收到消息回调 on_message、断连回调 on_disconnect（可能被调多次，实现必须幂等）；配对、错误分类、派发只写一份（`_JsonRpcEngine`），stdio 与 HTTP 的差异压缩成"怎么把一行 JSON 送出去、接回来"。
- **断连语义按阶段分**：transport 只报内部 `_ConnectionLost`（它不知道调用方处于哪个阶段）；门面在启动期（initialize / tools/list）转 `McpStartupError`、运行期（tools/call）转 `McpToolError`。engine 记住 `_failure`，断连后的新请求直接 `McpStartupError`，不往死连接上写（fail-closed）。
- **生命周期收干净**：`connect()` 握手失败先 `transport.close()` 再抛（不留半开进程，同一实例可安全重试）；stdio close 用 `killpg`（npx 启动器的孙进程握着管道，只 kill 直接子进程 reader 等不到 EOF、gather 挂死——同 shell.py 的坑）；HTTP close cancel 并收尸 writer 任务（while True 循环，不收就泄漏）。
- **错误分两层对齐 codex 语义**：server 起不来 / 握手失败 / `tools/list` 失败是 `McpStartupError`（这个 server 能不能用，上层按 required / optional 决定），单次 `tools/call` 失败是 `McpToolError`（这一次没成，正文回填给模型换路）。`isError: true` 是**正常返回的结果**不是异常——工具说"这事没成"，模型需要看到。
- **超时留给调用方**：配对层不设超时（startup 有握手超时、tools/call 有工具超时，各自 `asyncio.wait_for`），超时后 `result_future` 留在 pending 表，迟到的响应被 `_dispatch` 发现 `done()` 后丢弃，不悬挂。
- **连接断裂必有交代**：stdio 进程退出（`_watch`）、stdout EOF（`_read_loop`）、HTTP 网络错误（`_write_loop`）三条路都汇到 `fail_all`，等在途请求全部判失败——不报出来，主循环会永远挂着。
- **每次 run 连接一次、用完断开**：不跨 run 保持长连接，和"每个任务重建 AsyncClient"同一条思路——简单，代价是一次 TCP / 一次子进程 spawn。

故意没做：**resources / prompts / elicitation / sampling 全部不做**（server 主动发来请求回 `-32601`，收到通知忽略只留 debug 日志）；**不保持 HTTP 长连接推通知**（拿到自己那条响应就关流）。

### 3.31 `tools/mcp_manager.py`（392 行）：MCP 编排层——配置读取 + 启动编排 + 工具适配

`mcp_client.py` 管**一个**连接怎么说协议，这个文件管**一批**连接怎么编排进 agent。四个部分：

| 结构 | 行 | 职责 | 取舍 |
|---|---|---|---|
| `McpServerConfig` | 108-129 | 一条 server 配置：stdio（command/args/env/cwd）与 HTTP（url/http_headers/bearer_token_env_var）二选一 | frozen dataclass；共享 startup_timeout_sec（默认 10）/ tool_timeout_s（默认 120）/ required |
| `load_mcp_servers` | 133-160 | 读 `<工作区>/.agentlab/mcp.toml` 的 `[mcp_servers]` 段 | 文件不存在返回空元组（不打日志）；坏条目警告跳过 |
| `McpTool` | 203-242 | 一个 MCP 工具 → `Tool` 协议：name 合成 `mcp__<server>__<tool>`、参数补缺、结果转文本 | 回程传 `_raw_name` 原名，不拆字符串 |
| `McpManager` | 286-392 | 启动编排：逐个连接 → 拉工具 → 注册；`start`/`close` | required 失败抛 McpStartupError 中止 run；close 幂等 |

- **工具名加前缀** `mcp__<server>__<tool>`（对齐 codex 的命名空间做法）：两个 server 各有一个 `read` 工具时不打架，模型也知道工具来自外部服务；server/工具名里的非法字符（空格、点）统一洗成 `_`，不洗的话名字进不了 OpenAI 的 function 声明。
- **required / optional**（对齐 codex 语义）：optional 起不来 → 警告跳过、工具不上架；required 起不来 → `McpStartupError` 中止本次 run——`repl.py` 加了专属分支显示"MCP 服务起不来"，不落进"这是实现问题"的兜底分支。
- **inputSchema 补缺**：MCP 允许 schema 缺 `properties`（协议合法），OpenAI 的函数声明硬性要求 `type: object` + `properties` 对象，缺了会 400——适配时补上。
- **结果一律转文本**：text 块拼接，非文本块（image/audio/resource）标一句"没有取回来"；`isError: true` 转 `ToolResult(is_error=True)`（结果的一部分，模型需要看到）。
- **连接每次 run 重建**：CLI 每 run 用 `asyncio.run()`（连接绑定事件循环），所以没有跨 run 长连接；代价是一次子进程 spawn / 一次 TCP，换来 start 失败时资源必然被 finally 的 `close` 收干净。
- **坏工具不拖垮 server**：单个工具注册失败（schema 非法 / 名字撞车）警告跳过，同 server 的其他工具照常上架。
- **config 每 run 重读**：和 command_policy 同一条理由——文件小，随手改不用重启进程。

接线（`assemble.py`）：`_ask` 里在注册完内置工具后 `McpManager(load_mcp_servers(options.root))`，`try: await mcp_manager.start(tool_registry)` 后再建 Agent；`finally` 里 `mcp_manager.close()` 与 `client.aclose()` 并排。SYSTEM_PROMPT 加了一句 MCP 工具说明。

验证（/tmp 假 server + tmp 工作区写 mcp.toml，7 组全过）：config 解析（好条目进 / 缺 transport 与坏 args 跳过）、全链路（3 工具挂载、name 消毒、schema 补缺、echo 调用、isError 转换）、optional 起不来跳过、required 起不来中止、HTTP server 挂载 + 调用（顺带复验 202 通知响应）、装配冒烟（`_ask` 在 required 失败时中止 + finally 无任务泄漏）；ruff + mypy 全绿（顺手清掉了 agentlab 全域的既有 lint 问题）。

</details>

## 4. 里程碑

| 里程碑 | 内容 | 状态 |
|---|---|---|
| M1 | `llm/openai_compat.py` 真实 HTTP 适配器 | ✅ 真实请求已验证 |
| M2 | `tools/` 工具系统 + 文件工具 | ✅ 完成：`base.py` / `registry.py` / `builtin/fs.py`，由 `make_file_tools()` 一次装配 |
| M3 | `core/agent.py` 主循环 | ✅ 完成：`Agent.run()` 调模型 → 执行工具 → 回填 → 再调 |
| M4 | CLI 客户端、会话、上下文、事件流 | ✅ `cli/`（3.15）+ `core/events.py`（见变更记录）；审批随 `shell` 一起做（3.14） |
| M5 | 泛化：`shell` + `fetch`（+ 多根授权工作区，已放弃） | ✅ `shell` + 审批（3.16）、`fetch`（3.17）；`--allow` 实现后整体回滚。目标是「不只写代码」，见[三阶段总纲](goal-and-design.md) |
| M6 | 会话落盘与 `--resume`、可观测性 | ✅ 落盘层（3.18）、CLI 接线（3.19）、运行账本（3.20 数据层 + 3.21 CLI 接线 + 3.22 命名 review）、大输出落盘（3.24）；测试不写自动化——使用者明确用 `agentlab` 手测（3.21 定调） |
| M7 | 流式输出（逐 token 打字机） | ✅ 2026-12-02：`stream_completion` 契约 + SSE 解析 + `TextDelta` 事件 + 打字机渲染（3.26） |
| M8 | 上下文与审批（对齐 codex） | ✅ 2026-12-03/04：AGENTS.md 项目指令 + command_policy（allow/prompt/forbidden + 自检 + `--check-policy`）（3.27） |
| M9 | sandbox（OS 级隔离） | ✅ 2026-12-07：bwrap 三档（read-only / workspace-write / danger-full-access）（3.28）；当前限制见第 7 节 |
| M10 | 可扩展：skills + MCP | ✅ 2026-12-09：技能发现与加载（3.29）、MCP 客户端与工具接入（3.30–3.31）。现位于 `assembly/skill_discovery.py` 和 `tools/mcp/` |
| M11 | 跨会话记忆 | ✅ 2026-12-11：读注入（`assembly/prompt.py`）+ `save_memory` 写落盘（`tools/builtin/memory.py`，`b7246ee`）。原「程序化接口」（exec --json / SDK）按 12-10 定调搁置 |
| M12 | 会话管理 | ✅ delete / archive / unarchive / fork / `-l` 标题 / `--resume <ID>` 已落地（对齐 codex）；slash commands 扩充搁置（2026-12-14 定调不做，缺哪个加哪个）。多智能体协作列入学习专题 3.5 |

---

### M1 验收清单（8 项全部有真实证据）

证据来源：2026-11-20 的 4 个集成测试（真实 DeepSeek 服务），不再只来自 `MockTransport`。

- [x] 从环境变量读 `AGENTLAB_BASE_URL` / `AGENTLAB_API_KEY` / `AGENTLAB_MODEL`（缺 key 与填 key 两条路径都跑过，见 3.5）
- [x] `Message` → OpenAI `messages` 数组（含 `role="tool"`、并行 `tool_calls`）
- [x] `ToolDefinition` → `tools` 数组
- [x] `usage` 解析出 `cached_input_tokens`（DeepSeek 写法已验证）
- [x] `finish_reason` → `StopReason` 映射，未知值有兜底
- [x] **非流式**
- [x] 错误按 `base.py` 分类抛（401 → `AuthError`、连不上 → `NetworkError` 都实测过）
- [x] 函数内部不打印任何东西

2026-11-20 由 4 个集成用例验证，随后在当时的 HTTP 入口复验。历史输出见 §3.7。

---

## 5. 重构验收记录

基线 `202013e` 的评审将风险分为两类，一类会丢数据或产生未预期操作，另一类会影响 Agent 的核心行为。以下保留当时的问题编号、实验条件和结果。两个版本的评审分别编号，查找时请同时看批次。

| 批次 | 工作 | 状态 |
|---|---|---|
| 评审 | v2 全量重评：36 个源文件逐行通读 + 3 组离线复现；问题清单只留 4 项核心问题 | 2026-12-17 完成 |
| A | 会话 ID 全局唯一，防止同批编辑丢失，限制存档清理范围（v1 批次） | 2026-12-16 完成，验证见 5.1 |
| B1 | 执行语义：主循环按停止原因与步数决策；空流与结束依据缺失不执行工具；会话坏行与审批文案顺手修 | 2026-12-17 完成，验证见 5.2 |
| B2 | context 预算：每次请求前检查预算（闸门从"进场一次"变"每轮都在"） | 2026-12-17 完成，验证见 5.3 |
| B3 | memory 生命周期：REPL 逐轮刷新提示词与记忆 | 2026-12-17 完成，验证见 5.4 |
| B4 | MCP 生命周期：排队项发送前检查取消；已发送超时只报"结果未知" | 2026-12-17 完成，验证见 5.5 |

### Stage 1 验收

#### 5.1 A 阶段实测（v1 批次，2026-12-15 至 2026-12-16）

**P0-1 · 会话数据保护**　[SessionStore](../agentlab/storage/session.py) 对创建、追加、归档、恢复、分叉、删除使用同一把 Linux 目录锁，模型请求期间不持锁。活动和归档会话共享 ID，保存时复查打开时的文件版本。版本只在内存中保存，无须迁移 JSONL。[CLI](../agentlab/cli/repl.py) 在请求模型前处理已知冲突。

- 12 月 16 日统一 ID 判断。直接调用 `store.open("demo")` 或通过 `--session demo`、`--resume demo`、`--fork demo` 使用已归档 ID，都会提示先 `--unarchive demo`。CLI 退出 2，没有发起模型请求。空 ID 会被拒绝，`--resume` 不会新建空历史。同秒生成时，若原名和 `-2` 分别被两区占用，下一候选为 `-3`。
- 旧版本两区同名时，原先归档退出 0 并覆盖旧历史。现在归档、恢复、续聊和删除（包括 `--yes`）均退出 2，列表提示冲突。显式 `--fork demo` 退出 0，副本与活动历史逐字节相同，两份原文件均未改变。正常归档、恢复、分叉和两区各自的删除均通过，删除后可重新使用 ID。
- 4 个独立进程竞争首次保存，1 个创建成功，3 个明确报告冲突。旧句柄追加、向已有 ID 分叉均被拒绝，模拟复制中断未留残片。锁仅协调共用本地目录且遵循同一加锁约定的进程。新会话仍在首次保存时建文件，同时选中同一空闲 ID 的终端可能在保存时才收到冲突。

**P0-2 · 同批读写顺序**　[工具契约](../agentlab/tools/base.py) 默认串行。[注册表](../agentlab/tools/registry.py) 最多并行 4 个连续的只读调用，当前只有 read_file、list_files、grep 声明可并行。模拟快慢不同的 9 次读取，峰值 4，所有调用 ID 与返回顺序一致。读、编辑、编辑、读依次看到 `left right` 和 `LEFT RIGHT`。

[文件工具](../agentlab/tools/builtin/fs.py) 在目标目录内写临时副本。新建采用排他发布，已有文件核对版本后原子替换。模拟替换失败、外部修改和取消，未发布错误内容，普通权限位 0751 保持不变，临时副本已清理。检查与替换间仍有极短窗口，不能保证任意外部编辑器的并发写安全。原子替换会改变 inode，不保证保留其他硬链接关系、ACL 或扩展属性。

在临时 HOME 和工作区运行真实 CLI，输入文件为 `left right`。沙箱内第一次调用超时，隔离样本在沙箱外复测通过。

```text
$ agentlab -C <临时工作区> --session phase-a --max-steps 5 "只操作 example.txt。请在同一轮并列调用两次 edit_file，分别把 left 改为 LEFT、right 改为 RIGHT。再用 read_file 验证，只回复最终文件内容。不要调用其他工具。"
· 第 1 步
  ↳ edit_file {"path": "example.txt", "old_text": "left", "new_text": "LEFT"}
  ↳ edit_file {"path": "example.txt", "old_text": "right", "new_text": "RIGHT"}
    ✓ edit_file · 39 字符
    ✓ edit_file · 39 字符
· 第 2 步
  ↳ read_file {"path": "example.txt"}
    ✓ read_file · 39 字符
· 第 3 步
LEFT RIGHT

3 步 · in 6942 / out 345 · 缓存 4480 · 2443ms · deepseek-flash
```

另行检查磁盘内容为 `LEFT RIGHT` 加换行，且会话文件已生成。

**P1-7 · 输出副本清理范围**　[OutputArchive](../agentlab/storage/output_archive.py) 只在工作区真实子目录中清理超过 7 天、文件名格式及内容摘要相符的普通文件。验证过期副本已删除，复用副本刷新保留期，`notes.md`、近似命名文件、手工修改的副本、符号链接及其目标均保留。旧格式没有独立的归属记录，文件名与 8 位摘要是兼容旧副本的判据。成功存档的输出可按路径读回，消息压缩见 §5.3。

12 月 16 日复核通过 `ruff check agentlab` 和严格 mypy（36 个源文件）。本地文件工具异步脚本在沙箱内超时，同一脚本在沙箱外的临时目录复测通过。

### Stage 2 验收

§5.2–5.5 保留重构时的函数名和实测结果。后续目录和命名调整见 §5.6–5.7。

<details>
<summary>展开 2026-12-17 修复前的离线复现记录（基线 202013e）</summary>

**主循环执行边界（P0-1）**

假客户端返回"带一个工具调用的 assistant 消息"，只改变 `stop_reason` 与 `max_steps`：

```text
stop=tool_use max_steps=1: StepLimitError（达到最大步数 1，模型仍在调用工具）
  工具实际执行了：True
stop=max_tokens max_steps=3: StepLimitError（达到最大步数 3，模型仍在调用工具）
  工具实际执行了：True
stop=end_turn max_steps=3: StepLimitError（达到最大步数 3，模型仍在调用工具）
  工具实际执行了：True
```

三种情况工具都实际执行了才抛错：最后一步执行（第 1 行）、截断响应执行（第 2 行）、`end_turn` 与工具调用矛盾的组合照样执行（第 3 行）。

**会话读回坏行（原评审 v2 §4.2）**

同一个会话文件分别混入三种坏行，读回结果：

```text
[session] ts-oops: 崩溃 ValueError: could not convert string to float: 'oops'
[session] top-list: 崩溃 AttributeError: 'list' object has no attribute 'get'
[session] top-string: 崩溃 AttributeError: 'str' object has no attribute 'get'
```

**其他基线现象**

- P0-2：模拟首个 HTTP POST 阻塞、第二个 20ms 后超时，超时只发出 ID 0，解除阻塞后又发出已超时的 ID 1。本轮复核 `_JsonRpcEngine.request` 仍是"先同步入队、后 await"，路径未变。
- P1-1：流返回空 choices 的用量块、空流、半句后 EOF，均被构造为 `end_turn` 的正常 Completion。
- P1-3：预算 100、工具回填 3000 字符，下一次请求前估算不重新检查，直接发出。
- P1-4：写记忆后检查同一 REPL 下一轮与重新进入 CLI 的提示词，`[False, True]`——记忆在同一进程内不刷新。

</details>

#### 5.2 B1 执行语义实测（2026-12-17）

**P0-1 · 只有 tool_use 才执行工具**　[主循环](../agentlab/core/agent.py) 拿到 Completion 后先看 `stop_reason`：`incomplete` 或调用 ID 空/重复直接抛 `ResponseFormatError`（不执行、不写历史）；`end_turn` / `max_tokens` / `refusal` 带调用块时不执行，入历史前丢掉调用块只留文本；只有 `tool_use` 才执行；最后一步（`step == max_steps`）仍要工具时拒绝本批抛 `StepLimitError`。`StepLimitError` 语义改为"本批工具没有执行"。

假客户端 7 组（`/tmp/verify_b1.py`），"工具执行"计数为断言核心：

```text
[最后一步+tool_use]  StepLimitError  工具执行=0     ← 修复前这里是 1
[max_tokens+调用]    正常返回 max_tokens 执行=0 最后一条调用块数=0
[end_turn+调用]      正常返回 end_turn 执行=0 最后一条调用块数=0
[incomplete]         ResponseFormatError 执行=0
[空id] / [重复id]    ResponseFormatError 执行=0
[end_turn无调用]     正常返回
[tool_use 全程]      StepLimitError  工具执行=2     ← 第 1、2 步执行，第 3 步拒绝
```

**P1-1 · 流式解析区分"流坏在半路"与"完整收尾"**　[适配器](../agentlab/llm/openai_compat.py) 用两个标志判定：缺 `[DONE]`（EOF 中断）或缺任何内容块（空流）→ `StopReason` 新增的 `incomplete`；`[DONE]` 到了但服务端没给 `finish_reason` 保持旧兜底（对齐 codex 的宽松 fallback）。MockTransport 五种流（`/tmp/verify_b1_stream.py`）：

```text
[空流(只有DONE)]        → incomplete
[EOF无DONE]             → incomplete（正文增量照吐，收尾判坏）
[完整但无finish_reason] → end_turn（宽松兜底）
[完整有stop]            → end_turn
[半句后EOF]             → incomplete
```

**顺手修**　会话读回（[session.py](../agentlab/storage/session.py)）把顶层形状检查和 ts 解析移进 try 块：ts 非法、顶层非对象三种坏行各只跳一行、其余历史完整读回。审批文案（[prompt.py](../agentlab/assembly/prompt.py)）改为"按审批规则，命令可能直接执行，也可能先展示给用户确认"；真实任务里模型复述了这句新语义（1 步 · in 2211 / out 83）。

真实 CLI 回归（`--max-steps 6` 读 README）：2 步 · in 4664 / out 225，`read_file` 正常执行。`ruff check agentlab` + `mypy agentlab` 全绿。

#### 5.3 B2 context 预算实测（2026-12-17）

**P1-3 · 逐请求预算**　[compact_messages()](../agentlab/core/context.py) 在每次模型请求前运行。超预算时先截短工具结果，包括最近消息的正文。调用与结果仍保持配对，但部分证据可能丢失。仍超预算才按组删除旧消息，保护 system 与最近 `keep_recent` 条。具体影响见上文 3.1.2。

假客户端两轮任务（`/tmp/verify_b2.py`）：第一轮工具回填 5000 字符、预算 1000 token，断言第二轮**发出的**消息：

```text
第 一 轮发送：1 条，估算 6 tokens
第 二 轮发送：3 条，估算 183 tokens
第二轮里 tool 消息正文长度：317 字符（已压缩：原文 5000 字符）
第二轮估算是否在预算内：True
```

`compact` 两组场景（`/tmp/verify_b2_fit.py`）：

```text
场景 1（40 轮、每条 4000 字符）：121 条 81110 → 7430 tokens
  压缩 40 条、丢弃 0 条；system 保留；最近 8 条角色未丢、配对未断
  保护区内的 3 条 tool 消息也被压缩 ← 新语义
场景 2（200 轮、每条 50000 字符）：386 条（丢 215），23955 tokens ≤ 24000
  成对丢弃（无孤立 tool 消息）且保护 system + 最近 8 条
```

**边界（明确接受）**：本轮回填的超大结果若在收工前被压，落盘历史里也是压缩版——依赖 output_archive 的路径提示读回全文（历史单轨，不存两份）。语义摘要列入课程 3.1.4。

真实 CLI 回归（`--max-steps 6` 读 README）：2 步 · in 4194 / out 170，正常任务不触发压缩（无 `[ctx]` 日志）。`ruff check agentlab` + `mypy agentlab` 全绿。

#### 5.4 B3 memory 生命周期实测（2026-12-17）

**P1-4 · 记忆每轮 run 重读重拼**　system prompt 第四段（跨会话记忆）从 CLI 入口"进程启动拼一次"移到装配层 [build_system_prompt](../agentlab/assembly/prompt.py) 每轮 run 重读重拼——`save_memory` 写盘后，同一 REPL 的下一轮立即可见。`_Options.system` 只含进程期固定的前三段（通用规则 + AGENTS.md + skills）。对齐 codex 语义：codex 靠 memory 工具每次调用实时读盘获得"写后可见"（prompt 注入的摘要只在 initial context 构建时读一次），agentlab 记忆全量注入、无 read 工具，故以"每轮重读文件重拼 prompt"实现同一原则。代码层读优于让模型用 read_file 读：零工具调用、确定性（不依赖模型想起去读）、第一轮即生效。

离线（`/tmp/verify_b3.py`，隔离 HOME）：空记忆注入机制说明；模拟写盘后第二轮 prompt 含"用户最喜欢的颜色是蓝色"。

真实端到端（临时 HOME/会话/账本，不污染真实记忆），评审验收场景本身：

```text
$ printf '请调用 save_memory 工具，把「用户最喜欢的颜色是蓝色」存进记忆，其他什么都不要做。\n我喜欢的颜色是什么？\n:q\n' | agentlab --max-steps 8
› · 第 1 步
  ↳ save_memory {"content": "# 用户偏好\n\n- 用户最喜欢的颜色是蓝色。\n"}
    ✓ save_memory · 26 字符
· 第 2 步
我已通过 save_memory 把「用户最喜欢的颜色是蓝色」这一条写入记忆……
2 步 · in 4192 / out 146 · 缓存 3712 · 1912ms · deepseek-flash
› · 第 1 步
你最喜欢的颜色是蓝色。
1 步 · in 2144 / out 21 · 缓存 256 · 638ms · deepseek-flash
```

第二轮直接答出蓝色（v1 复现 `[False, True]` 的 False 半边，现已为 `[True, True]`）。`ruff check agentlab` + `mypy agentlab` 全绿。

#### 5.5 B4 MCP 生命周期实测（2026-12-17）

**P0-2 · 排队中取消不再发出，已发送超时只报"结果未知"**　[MCP 配对引擎](../agentlab/tools/mcp/jsonrpc.py) 新增 `JsonRpcEngine.drop_abandoned`：writer 发送前调用，调用方已经放弃（`result_future` done，超时或用户取消都算）的请求清出 pending 并回报——writer 跳过不发出。接线：`McpClient.connect` 把它作为 `should_send` 回调传给 transport，`HttpTransport._write_loop` POST 前检查（通知无 id 永远发）；stdio 的 send 是同步写入、无排队窗口，收下参数不用（对称签名免分叉）。顺带解决两处残留：被跳过的请求永远等不到响应、pending 记录泄漏；`fail_all` 清空 pending 后队列残留同样全部跳过。工具超时文案从"请缩小范围或换个方式再试"改为"结果未知，请先确认现状，再决定是否重试"——不诱导模型对同一件事再执行一遍。

对齐 codex 语义：超时从不重试，错误文本交给模型判断；"未发送 / 已发送"的精确区分报告未做——调用方超时离开后无人接收，且"结果未知"文案对两种情形都诚实，为罕见场景加跨层状态机属过度设计。

离线（`/tmp/verify_b4.py`，假 HTTP MCP server 挂起首个 tools/call 的 POST），评审验收场景本身：

```text
server 收到的 tools/call id 序列：[2]          ← 只有第一个，已放弃的 id 3 没发出
已放弃的请求不再发出：True
关闭后在途、待发、后台任务归零：True
```

真实端到端（临时工作区 + stdio 假 MCP server 的 echo 工具，验证 connect 签名改动未破坏 stdio 路径）：

```text
› · 第 1 步
  ↳ mcp__fake__echo {"message": "b4-check"}
    ✓ mcp__fake__echo · 8 字符
· 第 2 步
调用成功，返回内容是 `b4-check`，与传入的 message 一致……
```

`ruff check agentlab` + `mypy agentlab` 全绿。

#### 5.6 目录重构验收（2026-12-18）

- 验收时确认工作区内的参考仓库保留独立 Git 历史，MyAgent 的 Git 忽略该仓库。
- 禁用第三方包后仍可导入 `Message`、`AgentResult` 和 `LLMClient`。正常环境下，顶层、core 和 llm 包原有的 48 个导出均能访问。
- 在临时 HOME 和工作区运行真实 CLI，模型由本机 SSE 服务模拟。首轮调用 `save_memory` 和 MCP echo，第二轮读到新记忆。单次任务、恢复、归档、解档、删除和参数冲突验证通过。
- MCP 通过 stdio、HTTP JSON、SSE、required/optional、超时取消和连接回收验证。排队取消时服务端只收到第一个调用，关闭后无待发请求和后台写任务。
- Ruff 和严格 mypy 通过。离线构建 wheel，核对其中的 46 个 Python 文件与工作区逐字节一致，并从 wheel 导入 CLI、运行 `--list-sessions`。

#### 5.7 函数与变量命名（2026-12-18）

- 主循环仍从 `Agent.run()` 进入。用关键字构造时写 `Agent(llm_client=..., tool_registry=...)`。工具使用 `Tool.run(tool_arguments=...)`。
- 消息构造用 `Message.create_user_message(...)` 等方法。读取文本、工具调用和工具结果分别用 `get_text()`、`get_tool_calls()`、`get_tool_results()`。
- 工具注册和批量执行改为 `register_tool()`、`execute_tool_calls()`。内部转换用模块级私有函数，`agentlab.llm` 不再导出协议转换函数。旧 Python 名称未保留别名。
- CLI 参数、MCP 配置键、工具参数和会话文件格式沿用原约定。历史日志保留当时的写法。
- 扫描 45 个 Python 文件，未发现单字母变量或参数。Ruff、mypy、主循环停止条件、上下文压缩、文件工具、MCP 和本地模拟模型的 CLI 两轮对话通过。另核对了 5 种失败和 2 种中断的记账行为。

## 6. 变更记录

2026-12-18 将三阶段路线合并到[总纲](goal-and-design.md)，本页集中维护进度、学习实验与验收记录。原架构评审的复现记录见第 5 节，第一课的原始样本见 3.1.1。

<details>
<summary>展开开发时间线（含历史版本的决定和命名）</summary>

| 日期 | 变更 |
|---|---|
| 2026-11-17 | 初次建立项目骨架（types/events/llm/tools/loop + 58 个测试） |
| 2026-11-17 | **整体推倒重来**：一次性生成太多文件，无法逐个理解；改为"一次一个文件、每个文件现场验证" |
| 2026-11-17 | 目录结构三次调整，最终定为 `MyAgent/agentlab/` |
| 2026-11-17 | 重写 `types.py`，import 与对象构造验证通过 |
| 2026-11-18 | `types.py` 按 **OpenAI 协议**重塑：`Role` 增加 `tool`；`ToolUseBlock` → `ToolCallBlock`、`input` → `arguments`（JSON 字符串）；工具结果改为一条结果一条消息；`Usage` 增加 `cached_input_tokens` |
| 2026-11-18 | 新增 `agentlab/llm/`：`base.py` 定错误分类与 `LLMClient` 契约，`__init__.py` 导出 |
| 2026-11-18 | 新增 `docs/working-agreement.md`：把"怎么讲新文件、怎么控复杂度"写成固定约定 |
| 2026-11-18 | 提交 `a239380`（types + llm 契约 + 文档同步） |
| 2026-11-19 | 新增 `agentlab/llm/openai_compat.py`（353 行）：三个翻译纯函数 + `OpenAIClient`；全程 `MockTransport` 验证，未联网 |
| 2026-11-19 | `working-agreement.md` 第 2 节改写为"逐文件 → 逐功能 → 逐代码"；第 9 节补一条反馈信号 |
| 2026-11-19 | 命名调整：`ToolSpec` → `ToolDefinition`；`to_openai_messages`/`to_openai_tools`/`parse_completion` → `encode_messages`/`encode_tools`/`decode_response`；`Completion` 与 `complete()` 保持不动（贴协议）。改完重跑验证，脚本/ruff/mypy 全绿 |
| 2026-11-19 | 新增 `agentlab/tools/base.py`（166 行）与 `agentlab/tools/__init__.py`（21 行）：`Tool` 协议、`ToolResult`、`ToolError`、`truncate_output`。验证脚本、ruff（修掉 2 处 UP037）、mypy 全绿 |
| 2026-11-19 | `truncate_output` 由"按字符硬切"改为"切口对齐行边界 + `head_ratio` 可调"（188 行）：半行会让模型误判结构、`edit_file` 匹配失败。重新验证 8 项、ruff、mypy 全绿；截断的分页解法列为后续验收项 |
| 2026-11-20 | 新增 `tests/integration/`（conftest 32 行 + 4 个用例 109 行）：只测跨真实边界的契约；默认 `-m "not integration"` 不跑，缺 key 自动 skip。真 key 首跑 `4 passed in 2.29s`，**M1 收尾** |
| 2026-11-20 | 配置踩坑：根目录 `pytest.ini` 优先级高于 `pyproject.toml`，写进 pyproject 的 `markers`/`addopts` 完全不生效。配置集中到 `pytest.ini`，pyproject 里的 pytest 段落整段删除 |
| 2026-11-20 | 口径调整：集成测试**默认就跑**（删除 `addopts = -m "not integration"`），marker 只用于 `-m "not integration"` 选择性排除——几分钱不值得换来"真实边界永远没人测" |
| 2026-11-20 | **验证方式改为服务化**：删除 `tests/` 与 `pytest.ini`（`testpaths` 指向已删目录会报错）。理由：需要的是"改完重启、发请求看真实往返"，不是断言 |
| 2026-11-20 | 新增根目录 `main.py`（175 行）：FastAPI + uvicorn，`/health` + `/chat`。实测 `/chat` 1.2s 返回真实回答、缺 `text` 返回 422；依赖新增 `fastapi`、`uvicorn` |
| 2026-11-20 | 修 venv 搬迁残留：`.venv` 是从 `/home/afei/agentlab/.venv` 整体搬来的，`activate` 与 18 个 console script 里写死了旧路径——`source` 后 PATH 前端是**不存在的目录**，`python` 落到 conda base（`ModuleNotFoundError: uvicorn`），提示符却照常显示 `(.venv)`。批量改回新路径后 `which python` → `.venv/bin/python`，`mypy`/`ruff` 也可直接执行 |
| 2026-11-23 | 新增 `frontend/index.html`（13.2 KB）与 `GET /`：网页版对话测试台。单文件、零构建、无 CDN；展示 `stop_reason` / `latency_ms` / in-out tokens / 缓存命中 / `tool_calls` 原文 / 错误码，顶栏轮询 `/health`。`main.py` 增到 187 行 |
| 2026-11-23 | `frontend/index.html` 加内联 SVG favicon（data URI），消掉浏览器自动请求 `/favicon.ico` 产生的 404 噪音 |
| 2026-11-23 | **日志分诊**：`/chat` 每次往返打一行业务摘要（system 字数、问答各截 40 字、`stop_reason`、in/out/cached、工具数、耗时），失败时记 `ExceptionName → HTTP 码 + 原因`；`/health` 的访问日志用 `uvicorn.access` 上的 filter 挡掉（前端 15s 轮询 ≈ 每天 5760 行噪音）。实测 3 次 `/health` 零输出、`/chat` 两行（摘要 + 访问行） |
| 2026-11-23 | **前端目录改名**：`web/` → `frontend/`。服务入口一度改成 `backend.py`，当天又改回 `main.py`（用户决定）——文件名的价值不如"少一次迁移"，且它和 `agentlab/` 包平级，叫什么都只是入口。踩到的坑留作经验：`uvicorn.run("...:app")` 与 `_INDEX` 里的目录名都是字符串，改文件名必须同步改它们，否则前者报 `Could not import module`、后者让 `/` 返回 500 |
| 2026-11-23 | **删掉 `UsageOut` / `ToolCallOut` 两个镜像类**（`main.py` 187→175 行）：`ChatResponse` 的 `usage` / `tool_calls` 直接用 `types.py` 的 `Usage` / `ToolCallBlock`，pydantic 会为 dataclass 生成 schema，`/docs` 不受影响。理由：同一份数据写两遍必然漂移（`ToolCallOut` 已经静默丢了 `type` 字段）。代价明确接受：内部 dataclass 改字段名 = API 变更 |
| 2026-11-23 | 新增 `agentlab/tools/registry.py`（226 行）：`ToolRegistry` 六道守门（查表 / 解析 / Schema 校验 / 超时 / 兜异常 / 截断），`execute` 单发、`execute_all` 并行保序。`/tmp/verify_registry.py` 11 组用例全绿；ruff、mypy 通过（新增 dev 依赖 `types-jsonschema`） |
| 2026-11-23 | 新增 `agentlab/tools/builtin/`（`__init__.py` 9 行 + `fs.py` 504 行）：`read_file` / `write_file` / `edit_file` / `list_files` / `grep`，共用 `_Workspace` 根目录与越界检查（含软链接逃逸）。`/tmp/verify_fs.py` 20 组用例全绿；ruff、mypy 通过。首版 `list_files` 广度优先导致输出乱序，改为递归深度优先 |
| 2026-11-24 | `fs.py` 可读性整理（504→509 行）：`_arg_str` / `_arg_int` → `_get_str_arg` / `_get_int_arg`；`_walk` 内部 `visit` → `collect`，返回值统一成"返回 True 表示触到上限"，调用处 `complete = visit(...)` 改为 `truncated = collect(...)`；`display()` 注释改为如实说明——正常结果只给相对路径，但越界报错里仍会带出工作区根 |
| 2026-11-25 | **新增 `agentlab/loop.py`（143 行）：agent 主循环**（`main.py` 317→325 行、`agentlab/__init__.py` 3→7 行）。`Agent.run()`：`complete(tools)` → 有 `tool_calls` 就 `registry.execute_all()` → `Message.from_tool_results()` 回填 → 再调，最多 `max_steps=10`，用完抛 `StepLimitError`（HTTP 500）。`AgentResult` 带完整轨迹、累计 `usage`、`steps`、`model`、最后一轮 `reasoning`。`/chat` 改调 `Agent`，`ChatResponse` 加 `steps`、删除 `note`。实测：读 README 并概括 `steps=2`；读不存在的文件时模型并行 `read_file`+`list_files`，拿到错误后自纠；`max_steps=1` 正确抛错。顺带修复 `agentlab` logger 无 handler 导致 `[loop]` 日志静默丢失（`_setup_logging` 把 handler 同时挂到 `agentlab` logger） |
| 2026-11-25 | **切到 `deepseek-flash`**（DeepSeek-V4.1-Flash，1M 上下文，图片输入，默认 `reasoning_effort=high`）：`.env` 的 `AGENTLAB_MODEL` 改为 `deepseek-flash` 后重启，`/health` 回显 `deepseek-flash`，纯问答返回 `reasoning` 并打 `[think]` 日志行（实测 1211ms / in=1022 out=77 / reasoning 96 字）。边界：发起 `tool_calls` 时 effort=high 不返回 `reasoning_content`，effort=low 才带；`GET /models` 只列 `deepseek-flash` 与 `deepseek-v4-pro`，`deepseek-chat` / `deepseek-reasoner` 是网关会映射的旧名 |
| 2026-11-25 | **`/chat` 带上工具 + 思考入日志**：`complete(messages, tools=registry.definitions())`（`main.py` 295→322 行、`types.py` 269→278、`openai_compat.py` 357→367）。实测同一问题 input_tokens 9→991、模型正确点名 5 个工具；问"读 README"返回 `read_file` 的 `tool_calls`（`stop_reason=tool_use`）且 `note` 提示未执行。`Completion` 新增 `reasoning` 字段，`decode_response` 认 `reasoning_content`/`reasoning`，日志新增 `[think]` 行，`ChatResponse` 新增 `reasoning`。顺手修掉 `.env` 里 `eebcafAGENTLAB_MODEL=` 的误粘贴前缀（此前 model 配置实际未生效，只是恰好等于默认值） |
| 2026-11-25 | 新增根目录 `serve.sh`：后台启动 + 按启动时间生成日志文件（`log/YYYY-MM-DD_HH-MM-SS.log`），`log/` 进 `.gitignore`。实测两次启动生成 `17-43-32.log` 与 `17-43-38.log`，各自独立；启动失败时脚本打印日志末尾并非零退出 |
| 2026-11-24 | **工具接进服务**（`main.py` 240→295 行）：`lifespan` 里建 `ToolRegistry()` 并用 `make_file_tools(Path.cwd())` 注册 5 个工具，挂 `app.state.registry`；新增 `GET /tools`（`response_model=list[ToolDefinition]`，复用 dataclass 不立镜像类）；`/health` 加 `tools` 计数；`_setup_logging()` 改为幂等（`--reload` 子进程的 lifespan 也会装 handler）。实测启动日志打印"工作区 + 5 个工具名"，`/tools` 返回 5 项完整 Schema，`/chat` 829ms 正常，`openapi.json` 里三个路径都在 |
| 2026-11-26 | **命名清理**：logger 统一到模块导入路径（`agentlab.main` / `agentlab.loop` / `agentlab.tools`），修掉 `myagent` / `myagent.tools` 不在 `agentlab` 层级下、一旦加日志就绕过 handler 的隐患；`Agent` / `AgentResult` 字段与循环内变量改为 `system_prompt` / `last_llm_text` / `total_usage` / `tool_calls` / `tool_results`；`[chat]` 日志键 `q=` → `user=` |
| 2026-11-26 | **新增 `agentlab/session.py`（125 行）：会话**（`main.py` 325→378 行、`loop.py` 143→155 行、前端约 14 KB）。`SessionStore` 按 `session_id` 存历史；`Session.trim()` 保证 `system` 不丢、`assistant(tool_calls)` 与其 `tool` 结果成对丢弃；每会话一把 `asyncio.Lock` 罩住"读历史 → 跑任务 → 写回"。`Agent.run()` 加 `history` 参数；`/chat` 新增 `session_id` / `history_messages`，续聊时不再重复传 `system`（首轮定）。实测：同 id 第二句 `hist=2` 答出上一轮的名字、不同 id 说不知道；裁剪 37→10 条且零孤立 `tool`；并发两请求 `hist` 为 0 与 7 而非两个 0。发现新问题：模型会 `grep log/` 读别的会话日志，已记入已知问题（`policy.py` 处理） |
| 2026-11-26 | **新增 `agentlab/context.py`（162 行）：上下文预算**（`loop.py` 155→174 行，`Agent` 加 `max_context_tokens` 默认 24k）。`fit()` 两级处理：先压缩早期 `tool` 结果内容（保留 `tool_call_id` 配对，追加"原文 N 字符"说明），仍超预算再成对丢消息；`system` 与最近 `keep_recent` 条永不牺牲。token 按 2 字符 ≈ 1 粗估，定位是闸门不是账本。修掉一个自测发现的 bug：尾部边界跟着删除一起左移，会把保留区吃光只剩 `system`。实测 60696→8098 tokens、61→10 条，配对完整、入参不被修改；`/chat` 会话回归正常 |
| 2026-11-27 | **新增 `agentlab/policy.py`（117 行）：工具权限**（`registry.py` 226→245 行，加 `guard` 钩子与第 4 道守门；`fs.py` 509→536 行，`_Workspace` 收 `deny` 回调、遍历跳过；`main.py` 378→384 行装配）。默认拒绝 `.env` / `.env.*` / `log/` / `secrets/` / `*.pem` / `*.key`。两层同规则：registry 挡"点名要"，工作区 `files()` 与 `_walk()` 挡"遍历扫到"——只做一层会漏。拒绝走 `ToolResult(is_error=True)`，模型能看到理由换条路。自测发现只挡直连、`grep` 仍能扫出 `.env` 与 `log/`，补上遍历层后修复。实测 10 条规则判断 + 6 个工具调用全对；真实服务里让模型读 `.env`，它收到"策略禁止访问"并如实回报，凭据未进 prompt。第 7 节"模型读 `log/`"标记为已修 |
| 2026-11-27 | **重构：删掉 `agentlab/policy.py`，路径规则并进 `fs.py`（`PathRules`）**（`fs.py` 536→611 行，`registry.py` 245→231 行，`main.py` 384 行不改结构）。起于设计讨论：`policy.py` 自称"策略中枢"，实际只是路径黑名单，却被迫承担三层不同的事（禁工具、猜 `path` 参数、规范化路径），而规范化需要工作区根、它拿不到 → 只能比原始串。实测确认漏洞：`read_file docs/../log/a.log` 返回放行，而 `resolve()` 折叠后就是 `log/a.log`，文件真能读到。现在只有一个执行点：`_Workspace.resolve()` 拦完越界紧接着 `_check()` 查规则，5 个工具的 6 处路径入口全走它；遍历仍走 `files()`/`denied()`，两条路共用 `PathRules.hits`。`registry` 删掉 `Guard` 钩子与第 4 道守门（七道→六道）。验证：规则层 9 条判断、工具层 10 个调用（含 3 种 `..` 变体全被拒、写 `log/` 未创建文件、越界仍由第一层拦）；真实服务里模型读 `.env` 被拒并如实回报，grep 全仓搜 `AGENTLAB_API_KEY` 的 8 处命中全是文档与代码里的变量名 |
| 2026-11-27 | **撤掉权限层，`policy.py` → `PathRules` → 无**（`fs.py` 611→518 行、`registry.py` 233 行、`main.py` 384→378 行、`policy.py` 删除）。上一轮刚把 `policy.py` 压成 `fs.PathRules` 并封了 `..` 绕过，但用户仍判定设计不对——理由成立：它本质是 30 行字符串匹配，却被摆成"策略中枢"，为此背了 `denied_tools`（零使用）、`path_arg` 猜测（加 `shell` 即静默失效）、路径规范化（拿不到 `root`，只能做一半）三件不属于一层的事；且目标形态改为 CLI 后，硬隔离让位于可解释的审批。现在 `_Workspace` 只保留越界检查（明确注释为"功能边界，不是权限边界"），`make_file_tools(root)` 不再收规则，registry 六道守门不含权限，启动日志不再打印禁止路径。验证：`.env` 与 `log/` 恢复可读可搜（预期，非回归），越界读写仍被拦且文件未被创建；服务重启 + 真实请求 `read_file README.md` 正常。已知问题里两条暴露面标回未解决 |
| 2026-11-27 | **删除 Web 前后端，只保留 CLI 形态**（`main.py` 378 行、`frontend/index.html` 约 14 KB、`serve.sh` 全删；`pyproject.toml` 去掉 `fastapi` / `uvicorn`，mypy `files` 只剩 `agentlab`）。理由：目标改为本地单用户 work agent 后，HTTP 的三个卖点（远程访问、多会话复用、`/docs` 交互页）都不再需要，而代价是真的——多一层传输就多一套错误码、日志分诊和前端状态，而审批在终端里只是一个 `input()`。删后仓库暂无入口，验证改为 20 行脚本直调 `Agent.run()`（实测"读 README 前 5 行并概括"→ `steps=2`、in 2251 / out 106）；期间踩到 `load_dotenv()` 在 stdin 脚本里 `find_dotenv()` 断言失败的坑，改为显式 `.env` 路径 |
| 2026-11-27 | **新增 `agentlab/cli.py`（322 行）：终端客户端，`agentlab` 命令可用**。REPL（一个进程一个会话、历史在内存）+ 一次性模式（`agentlab "任务"`）；回答用 `rich.Markdown`，轨迹一行一个工具调用（按 `user` 消息切本轮，不按长度），末尾一行账（步数 / in / out / 缓存 / 耗时 / 模型）；`-C` 换工作区根（不改进程 cwd）、`--max-steps`、`--model`、`-v` 打开 `[loop]`/`[think]` 日志。每个任务重建 `AsyncClient`：`asyncio.run` 每次新建 loop，换来 Ctrl-C 干净中断。实测：一次性模式 `steps=2`、多轮记住 `42`、`--max-steps 1` / 缺 key / 工作区不存在三条错误路径均无 traceback。另外发现模型会自作主张写 `MEMORY.md`，默认 system prompt 补了"不要新建记忆/笔记文件" |
| 2026-11-27 | **新增 `agentlab/events.py`：run 过程事件，边跑边说**（`loop.py` +58 行、`cli.py` +41/-25 行、`events.py` 约 150 行）。四个事件 `StepStarted` / `AssistantReplied` / `ToolCallStarted` / `ToolCallFinished`，`type` 分别是 `step_start` / `assistant_reply` / `tool_call` / `tool_result`；字段只有标量与 `Usage`，为 4.14 R4 的 JSONL 落盘留好形状。`Agent.run(..., on_event=)` 逐个发出；`_emit` 吞掉订阅者异常只记日志（画不出来不该丢结果）。CLI 侧 `_stream_handler` 边跑边画：`· 第 N 步` / `↳ 工具 参数` / `✓ 工具 · 94 字符`，收尾 `_render` 只留回答与账，`_trail` 删除（否则轨迹会被打两遍）。两条取舍：工具结果只发 `chars` 不发正文（正文已在轨迹与会话，两个真相必然对不上）；不做逐 token 流式（要动 `LLMClient.complete` 返回类型）。验证：真实任务输出 `· 第 1 步 / ↳ read_file {...} / ✓ read_file · 94 字符 / · 第 2 步 / 回答 / 2 步 · in 2450`；REPL 两轮仍接得上历史（首轮 in 2442，第二句 in 1335）；ruff + mypy 15 文件全绿 |
| 2026-11-28 | **新增 `agentlab/tools/builtin/shell.py`（267 行）+ 审批回路（3.16）**。`Shell` 固定 cwd 为工作区根，`create_subprocess_shell` + `start_new_session`，超时 `killpg` 连子孙进程一起杀；stdout/stderr 分开标记、退出码写头部、超长走 `truncate_output`（16k，头 0.3）。审批 `Approver` 由 CLI 注入，无回调/非 TTY 一律拒绝（fail-closed）；CLI `_approval` 打印"即将执行 $ 命令"、`to_thread` 读 y/N、每 run 一把锁串行化。`Tool.tool_timeout_s` 允许覆写，`Shell` 设 3600 秒——基类默认的 30 秒会把"人思考"算成工具超时。6 条危险模式直接拒，docstring 明确"不是安全边界"。验证：脚本 12 项（cwd / stderr / exit 3 / 无审批 / 拒绝 / 危险判断 / 正常 `rm -rf build/` 不误挡 / 超时无残留 / 截断）+ 端到端两条（非 TTY 拒绝后模型如实报告；伪 TTY 喂 y 执行 `echo hello`，2 步、退出码 0） |
| 2026-11-30 | **新增 `agentlab/tools/builtin/fetch.py`（244 行）：GET 一个 URL 拿文本**（`cli.py` +7 行：导入、注册、system prompt 补一类）。三条边界写在文件头：不审批（无本机副作用，和 read_file 同级）、每次新建 client 不带 cookie/Authorization、协议白名单只放 http/https（`file://` 能读工作区外任意文件，必须在这个工具里拦）。实现上**先限字节再限字符**：`aiter_bytes()` 逐块累计到 512 KB 立即停读，不等 `response.text` 把整页读进内存；再 `truncate_output` 到 12k（头 0.6，网页结论在开头）。二进制按 content-type 拒收并给出"用 shell 落盘"的下一步；4xx/5xx 回 `is_error=True` 但正文照给——服务端说明本身就是模型要的答案。验证：/tmp 脚本 5 条（example.com 200/577 字节、404 回正文、PNG 拒收、docs.python.org 177 KB 截到 12050 字符、`file:///etc/passwd` 被 ToolError 拦）+ 端到端 `agentlab "用 fetch 抓取 https://example.com..."` 2 步答出 Example Domain（in 3551 / out 72 / 1316ms）；ruff + mypy 18 文件全绿 |
| 2026-11-30 | **修复 `UnicodeEncodeError: surrogates not allowed`**（`llm/openai_compat.py` +31 行）。根因：模型返回的 emoji 代理对被流式分块从中间切开，留下孤立代理项（`\ud83d`），或模型直接吐不配对的高位代理——Python 的 str 允许存，但下一轮请求里 `json.dumps(ensure_ascii=False).encode("utf-8")` 必抛；报错点在 httpx 的 `encode_json`，堆栈完全指不回是历史里哪条消息坏了。两层防线：`decode_response` 入口把孤立代理换成 U+FFFD（源头不污染历史），`encode_messages` 对所有出站文本、工具名、工具参数再洗一遍（**已经坏了的历史不用清会话**，下一轮自动修复）。合法 emoji 不受影响：U+1F600 是合成后的单字符，UTF-8 本就能编码。验证：/tmp 脚本 4 项（清洗不误伤 emoji / 出站编码 188 字节通过 / tool_calls 参数 / 解码侧）+ 真实请求带毒历史（修复前必现，修复后 39 in / 96 out 正常返回）+ CLI 端到端 fetch 任务无回归；ruff + mypy 18 文件全绿 |
| 2026-11-30 | **输入侧崩溃修复，清洗收敛到一个函数：新增 `agentlab/encodable.py`（33 行，`strip_unencodable`）**（`cli.py` +16 行、`openai_compat.py` 改为 import）。`sys.stdin` 用 surrogateescape 解码（PEP 383）：中英文输入法切换时终端送来半个多字节序列，Python 不报错，而是把每个坏字节换成一个没有字形的标记字符——屏幕上完全看不见，却跟着输入进历史，下一轮在 httpx 的 `encode_json` 里抛 `UnicodeEncodeError`；同一机制也覆盖被切开的 emoji。做法：删掉整个代理区（`\ud800`–`\udfff`）的字符，两类残片一个动作，不再区分"删"与"换 `�`"——后者要两个函数，且删除区间是替换区间的子集，平行命名始终别扭。`_clean_input` 在 REPL 与一次性 argv 两个入口调用；`encode_messages` 的 9 处字段兜底沿用同一函数，旧会话不必清。验证：`你好\udc80世界`→`你好世界`、`x\ud83d`→`x`、正常 😀 原样；ruff + mypy 19 文件全绿 |
| 2026-11-30 | **多根授权工作区（`--allow`）实现后整体回滚**：功能本身跑通了（只读附加根、`resolve(write=True)` 拒写、附加根路径给绝对路径、`normalize_allow` 去重、端到端两条任务 + 6 组纯逻辑验证），但判定**收益不抵概念成本**——典型场景（参考资料在别处）用换 `-C` 或先把文件拷进工作区就能解决，而它换来一个不对称概念（只读附加根 + 绝对路径规矩），还要在提示词里解释一遍。按"一次一个文件、每步都可验证"的约定直接 `git checkout` 回滚 3 个代码文件 + 3 份文档，代码回到单根 `Workspace`（105 行）；文档只保留决策记录。ruff / mypy 19 文件全绿，端到端任务重跑正常 |
| 2026-11-30 | **`session.py` 重写：JSONL 落盘（149→293 行）**，M6 第一项开始。`Session` 保持纯数据（id / messages / `append` / `trim`，不碰磁盘），新增 `SessionStore`（`open` / `save` / `ids` / `latest`），删除 Web 时代那个同名类（LRU 表 + 全局锁，按 4.14 约定替换）。一个会话一个 `~/.agentlab/sessions/{id}.jsonl`（`AGENTLAB_SESSIONS` 可覆盖），一条消息一行、带 `type`，格式是自定的 `{role, blocks}` 而不是 OpenAI wire shape——后者会丢掉 `ToolResultBlock.is_error`。四个边界：坏行/未知 `type` 跳过并记 warning（截断的尾行是常态）、未知内容块只跳那一块、id 白名单 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`（id 会拼成文件名）、写入前 `strip_unencodable`（代理字符会让 `fh.write` 抛 `UnicodeEncodeError`）。`save` 先写盘再更新内存；读回时按 `max_messages` 裁剪（system 保留、tool 不孤立）；空会话不建文件，`latest()` 才不会翻到空壳。验证：`/tmp/verify_session.py` 10 组（落盘/读回逐条相等/is_error 保住/跨进程读回/非法 id 拒绝/坏行跳过/裁剪/surrogate）+ CLI 端到端无回归（3 步 in 5283 / out 206）；ruff + mypy 19 文件全绿。**`cli.py` 尚未接线**，`:q` 仍然丢历史，`--resume` 是下一步 |
| 2026-11-30 | **`session.py` 命名与签名收紧（review 反馈，293→307 行）**。四件事：① 转换函数改成 `源_to_目标`——`_encode_block`/`_decode_*` → `_block_to_record` / `_message_to_record` / `_record_to_block` / `_record_to_message`（目标叫 record 不叫 dict：dict 是实现细节；`llm/openai_compat.py` 的三个 `encode_*`/`decode_*` 不动，理由见 3.5 的命名决策，模块名已经把目标说清且它们是包外 API）；② 类名 `Sessions` → `SessionStore`（"它就是存会话的仓库"，与 `Session` 一眼能分）；③ `append` → `save`，避免和 `Session.append` 撞名，**仍保留 `*messages` 参数**——只传 `session` 就得在 store 里记"已写到第几条"的游标，而 `trim()` 从头删消息会让游标错位；④ `_read(session_id, path)` 去掉 `path`（自己 `self.path(id)` 推），杜绝 id 与 path 不匹配。验证：`/tmp/verify_session.py` 同 10 组全过、ruff + mypy 19 文件全绿 |
| 2026-12-01 | **`llm/openai_compat.py` 三个转换函数随 review 全仓统一改名**：`encode_messages` / `encode_tools` / `decode_response` → `源_to_目标` 式命名，`_parse_usage` → 同规则的私有转换函数（现名 `_openai_to_usage`）；`llm/__init__.py` 的 re-export 与两处 `__all__` 同步，模块 docstring 的命名理由重写。规则：`源_to_目标`，两端都写、顺序固定，目标按**落地的形状**命名（请求里的字段 / 回来的对象 / 磁盘上一行 `record`）。代价明确：`encode_*` / `decode_*` 曾是 3.5 与 4.11 里写死的决策，本轮把这两节改成"被替代"，历史变更行不动。验证：`/tmp/verify_openai_compat.py` **未重跑**（脚本里还是旧名，本轮无逻辑改动），改为运行时直调三个新名字（`messages_to_openai` → `[{'role': 'user', 'content': '你好'}]`、`tools_to_openai` 两层壳、`openai_to_completion` 认 DeepSeek 的 `prompt_cache_hit_tokens` 得 `cached=2`）+ 真实请求端到端（`agentlab -C /tmp/e2e/project`，2 步 in 3405 / out 103，`list_files` 参数正常）；ruff + mypy 19 文件全绿 |
| 2026-12-01 | **`cli.py` 接线会话落盘（429→579 行）**，M6 第二项完成：`--resume`（接最近一个）、`--session <id>`（指定 id，有就接上、没有就以该 id 新建）、`:sessions`（列会话，`*` 标当前）、`:reset` 换新 id、`:q` 打印"已落盘"。参数为什么是两个：`--resume [id]` 的 `nargs="?"` 会吞掉后面的任务（实测 `agentlab --resume "任务"` → `prompt=None` 报非法 id），拆开后各自语义唯一，同时给出由 `parser.error` 拒绝。新 id 用 `YYYYMMDD-HHMMSS`（可读、可排序、能敲进 `--session`），同秒撞车加 `-2`；`SESSION_ID = "local"` 删除。会话说明由 `_open_session` 返回字符串而非直接打印，好让 REPL 把它排在横幅之后；落盘失败（`OSError`）只提示不抛，因为 store 是"先盘后内存"、失败时两边都没有这一轮。`:reset`/`--resume` 都不删旧文件（只追加，删了就没法回退）。验证：单发一轮写出 `20261201-003120.jsonl`（2 行）；换进程 `--resume` 读到"接上 2 条历史"并答出上一轮记的暗号「蓝色海豚」（模型无跨会话记忆，答对即证明来自文件）；`--session demo` 两次走通"新建"与"接上 2 条"；三条错误路径（空目录 resume / 非法 id / 参数冲突）退出码均 2；`:sessions`+`:reset`+`:q` 管道喂 stdin 走通；ruff 全过、mypy 19 文件无问题 |
| 2026-12-01 | **`cli.py` 按 review 收紧命名并补 `--list-sessions`（579→616 行）**：`_open_session` → `_resolve_session`（不给参数是新建、`--resume` 是查最近，"打开"说不准），返回值从裸 `tuple[Session, str]` 换成 `_ResolvedSession(session, notice)`；`_run` 里 `last_user` / `fresh` → `last_user_index` / `turn_messages`（前者是下标，后者是"这一轮的消息"）。新增 `-l/--list-sessions`：不进 REPL 就列会话，解决"想看 id 得先开 REPL"；与任务 / `--resume` / `--session` 同用 `parser.error`。验证：`--list-sessions` 两个会话正常列出、空目录提示、带任务时退出码 2；REPL `:sessions` 仍标 `*`；ruff + mypy 19 文件全绿 |
| 2026-12-01 | **新增 `ledger.py`（284 行，3.21 前叫 `runs.py`）：运行账本**。一条 run 一行 JSONL（`~/.agentlab/runs.jsonl`，`AGENTLAB_RUNS` 可覆盖），`RunRecord.from_result` / `from_error` 两个入口、`RunLog.append` / `records` / `summary`、纯函数 `RunSummary.from_records`；失败也记（token 记 0，汇总因此是下限）；扁平结构、坏行跳过。验证：真跑一条任务落一行（in 2252 / out 111 / cached 1024）、造失败记录、汇总 3 条（cache 45.5%）、半截 JSON 被跳过；ruff + mypy 20 文件全绿。**未接线 CLI**；测试项与 working-agreement §4 的冲突已在 3.20 记录 |
| 2026-12-01 | **命名再按 review 收紧**：`main()` 里 `resolved` → `resolved_session`（它不会飞，是个会话）；`ToolResult.ok()` → `ToolResult.success()`（与 `fail` 对称，`ok` 和 `content`/`is_error` 那种字段名混在一起读不出动作），`fs.py` 7 处调用同步；`base.py` 50-59 行。验证：ruff + mypy 19 文件全绿，真实调 `read_file` / `list_files` 走 `success` 分支返回 `is_error=False` |
| 2026-12-01 | **按 review 收尾**：① 不做自动化测试——使用者明确用 `agentlab` 手测，`working-agreement` §4 的冲突按此消解（progress 第 5 节第 2 条改写、M6 行同步）；② `runs.py` → `ledger.py`（类 `RunLog` → `RunLedger`、`~/.agentlab/runs.jsonl` → `ledger.jsonl`、`AGENTLAB_RUNS` → `AGENTLAB_LEDGER`）：`runs` 像「跑了几次」，实际存的是账，`ledger` 一次说清。改名后重跑真实验证：in 2253 / out 86 / cached 1918、汇总 cache_hit_rate 85.1%、半截 JSON 被 `[ledger]` 跳过；ruff + mypy 20 文件全绿 |
| 2026-12-01 | **`cli.py` 接线账本（616→720 行）**：`_run` 里建 `RunLedger`，成功走 `append_result`、失败在 `StepLimitError` / `AuthError` / `LLMError` / 兜底四支各记一条（中断不记；3.23 起四支汇到同一个记账块），`OSError` 只提示；新增 `--stats`（在开会话之前处理，与任务 / `--resume` / `--session` / `--list-sessions` 互斥）；`_print_stats` 空账本说"还是空的"、有失败时标"合计是下限"。验证：真实任务落一行且与终端账逐字段一致、`--max-steps 1` 落 `ok:false`、`/proc/nope` 写失败不影响回答（exit 0）、参数互斥 exit 2；ruff + mypy 20 文件全绿 |
| 2026-12-01 | **按 review 改命名（ledger 284→339、cli 720→734、openai_compat 357→375）**：① 不按会话拆账本文件，`session_id` 作为一列 + `records_of_session` + `--stats --session`；② `ok`→`success`；③ 转换函数改模块级 `_源_to_目标`（`_agent_result_to_record` / `_error_to_record` / `_record_to_json_line` / `_json_line_to_record` / `_records_to_summary`），删掉 `RunRecord.from_*`，cli 改调 `append_result` / `append_error`；④ `wire` 与重复词全部改掉（`messages_to_openai` / `tools_to_openai` / `openai_to_completion` / `_openai_to_usage`）；⑤ 缩写变量与 JSON 字段名写全；⑥ `records()` / `summary()` 拆出 `*_of_session`。规则写入 `working-agreement` 第 10 节。验证：真实运行落一行、`--stats` 与会话过滤、失败记录、旧格式行提示、互斥 exit 2、`/proc/nope` 写失败不影响回答；ruff + mypy 20 文件全绿 |
| 2026-12-01 | **记账收敛到一处，删掉 `cli._note_failure`（cli 734→716 行）**：失败分支不再 return，只把 `error` / `step_count` 交给 try 之后唯一的记账块（`result` 有值走 `append_result`，否则走 `append_error`），`try/except OSError` 从两处并成一处；`store.save` / `_render` 挪到记账之后。验证：成功 / `--max-steps 1` / `bad-key` 三条路径落账字段逐项正确、Ctrl-C 账本行数不变、失败路径 `/proc/nope` 落盘失败只提示 exit 0；ruff + mypy 20 文件全绿 |
| 2026-12-01 | **大输出落盘（新增 `spill.py` 72 行；base +54、registry +13、shell +19、fetch +5、cli +4）**：>2000 字符的工具结果先写副本到 `<工作区>/.agentlab/spill/<工具>-<哈希>.txt`，提示语放在结果最前面（压缩到 300 字符后路径仍在）；`shell` / `fetch` / `registry._fit` 三处调用，`truncated` 为真时不重复落盘；落盘方用 `SpillSink` Protocol 接住，`tools/base.py` 仍不 import 文件系统；`.agentlab` 进 `IGNORE_DIRS` 与 `.gitignore`。验证：43k 输出真跑落盘 45,928 字节、第二次 run 按路径读回被砍段落（2 步 3916 token）、`list_files` 不列副本；ruff + mypy 21 文件全绿 |
| 2026-12-02 | **目录分包与命名去缩写**（`4100fd2`）：`types`/`events`/`loop`/`context` → `core/`；`session`/`ledger`/`spill` → `storage/`（按 4.11 改名 `run_usage`/`output_archive`），JSONL 读写（坏行跳过）抽成共用 `storage/jsonl.py`；`cli.py`（720 行）拆 `cli/` 子包（入口 / 装配 / 交互 / 渲染 + `__main__.py`）；`encodable.py` → `core/textutil.py`。映射表记在文档头部；ruff + mypy 全绿 |
| 2026-12-02 | **M7 流式输出**（`fc548c0`，base +40、openai_compat +206、loop +32、events +20、render ±30）：`LLMClient.stream_completion()` 契约（默认实现回退 `complete`，假客户端仍只需实现 `complete`）+ `StreamChunk`（`text` 增量 / `completion` 收尾二选一）；`OpenAIClient` SSE 解析 + `_StreamAccumulator`（text 拼接、tool_calls 按 index 累积）；主循环逐块发 `TextDelta` 事件；渲染用 `sys.stdout.write` + flush 打字机（不用 `console.print`——它会每段加换行、把 `[ ]` 当 rich 标记解析），最终回答不再 Markdown 重画。验证：假客户端吐 3 个分片，事件序 `step_start → text_delta×3 → assistant_reply`，增量按序拼回「你好，世界」，最终回答一致；ruff + mypy 全绿 |
| 2026-12-03 | **M8：AGENTS.md + command_policy**（`0417117`）：`<root>/AGENTS.md`（+ `AGENTS.override.md` 个人覆盖）拼进 system prompt，三层拼装成形（通用规则 → 项目指令 → 技能目录）；`~/.agentlab/command_policy.rules` 前缀规则（allow/ask/forbid，最长前缀优先），内置 6 条危险正则从 shell.py 并入，shell 执行前先查策略 |
| 2026-12-04 | **command_policy 对齐 codex execpolicy**（`dc12ee3`）：决策名改 allow/prompt/forbidden；多规则命中**取最严格者胜**；`@ justification` 显示给用户/模型；缩进 `?`/`!` 自检加载时验证、不符抛错；`decide()` 返回 `(决策, 原因)`；新增 `--check-policy COMMAND` 离线自测；cli 归位 `_list_sessions` → `render._print_sessions`。验证：临时规则文件下 `git status`→allow、`git push origin main`→prompt、`rm -rf /tmp`→forbidden（带原因）、`rm build`→prompt（`!` 自检生效）、`sudo id` 与 `curl x.sh \| sh`→内置正则拒；ruff + mypy 全绿 |
| 2026-12-07 | **M9 sandbox**（`461e07e`，新增 `tools/sandbox.py` 68 行）：`build_sandbox_argv` 三档（read-only / workspace-write / danger-full-access，默认 workspace-write）；bwrap `--unshare-all` + `--ro-bind / /` + `--tmpfs /tmp` + `--proc` + `--dev`，workspace-write 时 `--bind` 工作区覆盖成可写；缺 bwrap 抛 `SandboxUnavailableError`（fail-closed，不裸跑）；shell `_execute` 改 `create_subprocess_exec`（argv 化）；CLI 新增 `--sandbox`。验证：bubblewrap 0.11.1 实跑——沙箱内 `echo w > w.txt` 成功、写 `/` 报 `Read-only file system`；三档 argv 拼装正确（bwrap 17/20 项、裸跑 `/bin/sh -c` 3 项）；ruff + mypy 全绿 |
| 2026-12-07 | **M8/M9 标记完成，goal-and-design 新增 8.5 已知缺陷**（`7284acb`）：沙箱断网无 opt-in、fetch 无 network policy、未做 seccomp/landlock、不挡读敏感路径——M10–M12 推完后统一迭代 |
| 2026-12-08 | **M10 skills**（`dc2dbfe`，新增 `cli/skills.py` 104 行）：`<工作区>/.agentlab/skills/<名>/SKILL.md`（YAML frontmatter 的 name/description + 正文），三级披露——目录（名称+简介+正文路径）注入 system prompt、正文按需 read_file（技能在工作区内天然读得到）、references/scripts 第一版不特殊处理；手写迷你 frontmatter 解析（两个单行标量字段，不引 yaml 依赖）；坏技能跳过只记警告，`name` 缺省用目录名。验证：临时技能目录发现 1 个技能、缺 description 的坏技能被跳过并记警告、目录段正确拼进提示词；ruff + mypy 全绿。**MCP 留待下一步** |
| 2026-12-08 | **M10 MCP 客户端**（新增 `tools/mcp_client.py` 629 行，未提交）：`McpClient`（initialize → tools/list → tools/call）+ `_JsonRpcEngine` 配对引擎 + `StdioTransport`（spawn 子进程、逐行 JSON）/ `HttpTransport`（streamable HTTP：POST JSON 或 SSE、`Mcp-Session-Id` 头）；transport 不认识配对层：`connect(on_message, on_disconnect) -> send` 回调式接线（review 两轮收紧：函数名动词开头、字段名点明角色、去掉 transport→session 循环依赖）；错误两类：`McpStartupError`（连接层，上层按 required/optional 决策）与 `McpToolError`（单次调用，回填模型）。对齐 codex 语义：协议版本只宣告 2025-03-26（收 2025-03-26 / 2024-11-05）、initialize 后必发 `notifications/initialized`、`isError: true` 当结果不当异常、未订阅能力收到请求回 -32601、通知忽略。**第三轮 review 修复**（A1-A3/B4/B5/C6/C7/C9/C11/C12）：stdio `start_new_session`+`killpg` 杀进程组（npx 孙进程握着管道会让 close 挂死，同 shell.py）；HTTP close cancel 并收尸 writer 任务（否则任务泄漏 + close 后调用永久挂起）；connect 握手失败先关 transport 再抛（可安全重试）；断连按阶段转异常——transport 报内部 `_ConnectionLost`，启动期转 `McpStartupError`、运行期转 `McpToolError`；engine 记 `_failure`，断连后新请求直接拒绝（fail-closed）；HTTP 通知响应（202/204 空 body）不解析 body（原来会误判非 JSON 连接断）；transport 类型收紧、assert 换明确异常、SSE 冗余条件清除。验证：/tmp 假 server 五套脚本——stdio 全链路（握手/list/echo/isError）、四类失败、HTTP 纯 JSON + SSE 双路径、握手超时 1.0s 精确触发、反向请求回拒、修复专项（孙进程 kill 不挂死 / writer 任务无泄漏 / 失败重连 / 断连后拒发）；ruff + mypy 全绿。编排层（mcp.py）与 CLI 接线下一步 |
| 2026-12-09 | **M10 收官：MCP 编排层 + CLI 接线**（新增 `tools/mcp_manager.py` 392 行，未提交）：`McpServerConfig` + `load_mcp_servers`（读 `.agentlab/mcp.toml` 的 `[mcp_servers]` 段，坏条目警告跳过）+ `McpTool`（工具名合成 `mcp__<server>__<tool>`、inputSchema 补缺 `properties`、结果转文本）+ `McpManager`（required 失败中止 / optional 跳过，close 幂等）。接线：`assemble._ask` 在注册内置工具后 `start(registry)`、finally 里 `close`；`repl.py` 给 `McpStartupError` 加专属分支（required 起不来是配置问题，不落"实现问题"兜底）；SYSTEM_PROMPT 加 MCP 说明。连接每次 run 重建（跟随 `asyncio.run` 架构）。修了一个自己写的 bug：args 缺省（HTTP 不配 args）被误判成"类型错误"。顺手清掉 agentlab 全域既有 lint 问题（6 文件 import 排序 + 5 处长行）。验证：/tmp 假 server + tmp 工作区 7 组全过（config 解析 / 全链路挂载与调用 / name 消毒 / schema 补缺 / isError 转换 / optional 跳过 / required 中止 / HTTP 挂载 / 装配冒烟无泄漏）；ruff + mypy 全绿。M10 收官，下一步 M11 程序化接口 |
| 2026-12-10 | **存储坐标两化 + 两级合并（未提交）**：手测暴露「启动目录」坐标（`.env` 跟 cwd 走，cd 换目录静默丢 key），定案见 goal-and-design 4.15。改动：① `.env` 回退链 `_load_env_files`（`<root>/.env` 优先 + `~/.agentlab/.env` 兜底，load_dotenv 不覆盖已有变量所以先读先赢）；② `AGENTS.md` 三级合并（`~/.agentlab/AGENTS.md` → `<root>/AGENTS.md` → `<root>/AGENTS.override.md`，顺序即优先级）；③ skills 两级（`load_skills` 扫 home + root 同名项目覆盖；**全局级注入正文**——home 在 read_file 沙箱外读不到，所以全局技能注入式、项目级按需读，`_strip_frontmatter` 去元数据）；④ mcp.toml 两级（`load_mcp_servers` 扫 home + root 同名 server 项目覆盖，抽 `_load_from_file`）；⑤ output_archive 加 7 天清理（`_prune_expired`，构造实例时清，mtime 过滤天然不误删）。修了自己引入的两个笔误（keyword-only 调用漏参数、home 路径多拼一层 `.agentlab`）。验证：/tmp/test_two_level.py 5 组全过；旧回归（manager 5 + asm 2 + 四套 9/8/2/5）全过（旧脚本加 HOME 隔离以适配两级读取）；ruff + mypy 全绿 |
| 2026-12-10 | **MCP 装配分层修正（未提交）**：`McpManager.start` 不再直接操作 `ToolRegistry`——tools/ 层的编排不该依赖 CLI 层的注册表。改成 `load_tools() -> tuple[McpTool, ...]` 只做「连 + 转」（连接 server、适配成 McpTool，命名对齐"加载工具"的调用方视角），注册循环（含撞名/schema 非法的警告跳过）移到 `assemble._ask`；`mcp_manager.py` 删掉 `ToolRegistry` import 和 `loaded_tools` 计数。日志措辞「已挂载」改「已适配」。验证：manager 回归 5 组 + asm 2 组 + 两级冒烟全过（回归脚本同步改新签名）；ruff + mypy 全绿 |
| 2026-12-11 | **M11 跨会话记忆（`b7246ee`）**：读路径 `assembly/memory.py`（启动读 `~/.agentlab/memories/MEMORY.md`，拼成 system prompt 第四段：通用规则 → AGENTS.md → skills → memory，空记忆也注入机制说明）；写路径 `tools/builtin/memory.py`（`save_memory` 覆盖式工具：空内容 fail、>8000 字符 fail、mkidr + write_text 落盘）；装配层从 cli/ 分出（`assembly/`），`assemble._ask` 注册 `SaveMemory`。见 working-agreement 11 节落地范式。M11 收官，原「程序化接口」搁置 |
| 2026-12-11 | **M12 会话管理：delete / archive / unarchive（本提交）**：对齐 codex `session_archive_commands.rs` 语义——archive 只找活动区、unarchive 只找归档区、delete 两区都找；归档用 `archived/` 子目录移动（`ids()` 的 glob 不递归，归档会话自动从 `--resume` / `-l` 主列表消失）；delete 默认交互确认（写 stderr、y/yes 才删、取消是正常出口），非交互终端又无 `--yes` 是**错误**（codex：无 tty 无 --force 即报错）；CLI 新增 `--delete/--archive/--unarchive <ID>` + `--yes`，与 codex 的差异（codex `--force` 要求 UUID，agentlab id 无名字层故 `--yes` 对任何合法 id 成立）记在 `_run_session_action` docstring；`-l` 增归档段（`--unarchive <id>` 恢复指引），REPL `:sessions` 同源生效；里程碑表/8.4 同步（M11=memory ✅、程序化接口搁置）。验证：/tmp/test_session_actions.sh 16 场景全过（三态流转 / 重复归档 / 不存在 id / 路径穿越 id / 非交互拒绝 / 取消与确认的真实退出码 / 归档区删除 / 参数冲突三连 / latest() 跳过归档区）；ruff + mypy 全绿 |
| 2026-12-14 | **`-l` 会话列表加标题（本提交）**：对齐 codex `display_label` 语义（有名字用名字、没名字用第一条消息 preview）——agentlab 会话没有名字层，标题取文件里**第一条有文本的 user 消息**：`Session` 加 `preview` 字段，`_read` 读回时顺手收集（必须在 `trim()` 之前收——裁剪从头删消息会把它删掉；不单独落盘，消息本身就在文件里，存两份必然漂移）；`_print_sessions` 活动/归档两段行内用 `flatten_and_clip(preview, 24)` 压平并截断（中文一字两列，30 会把条数挤折行）。验证：真实 `agentlab -l` 10 个会话全部带标题；/tmp 隔离环境归档段同样生效；ruff + mypy 全绿 |
| 2026-12-14 | **修 `--resume <ID>` 被静默吞成任务（用户实测踩到，本提交）**：`--resume` 原是 store_true，`agentlab --resume <id>` 的 id 落到位置参数 prompt 被当成新消息发给模型（花一次 API 钱把会话 id 当问题答了）。改 `nargs="?"`（const=True）：不带值接最近、带 ID 恢复指定**已存在**会话（对齐 codex `codex resume <SESSION_ID>`）；被吞的值必须过 id 白名单且会话存在，否则报错 exit 2 并给出路（-l 查看 / --session 新建）——3.22 拆参决策反转，理由：当年怕「任务被吞成 id」，但拆开后「id 被吞成任务」更隐蔽更贵；误伤面核对过（任务字符串须长成时间戳且有同名会话，现实不存在）。顺带支持 `--resume <ID> "任务"` 接指定会话单发。验证：恢复指定会话（:q 管道不调 API）/ 不存在 id 报错 / 非法 id 报错 / 不带值接最近回归 / 互斥回归，全部贴真实输出；ruff + mypy 全绿 |
| 2026-12-14 | **fork：复制会话开新枝（本提交）**：对齐 codex `codex fork <SESSION_ID>`（新 id、历史完整复制、之后两边各自追加互不影响；源只认**活动**会话，归档的先 `--unarchive`）。存储层 `SessionStore.fork_session(source, new)` 用 `shutil.copyfile` 字节级复制——不解析不裁剪，坏行/未知 type/原始 ts 原样保留，逐字节相同；`copyfile` 不带 mtime，fork 出的会话在 `-l` 自然排最前。CLI `--fork [ID]` 与 `--resume` 同构（不带值 fork 最近，对应 codex `--last`；agentlab 无 picker，"选一个"由 `-l` + 带 ID 承担），fork 后直接进新会话继续；`--fork` 与 `--resume/--session`、`-l`、`--stats`、会话管理三兄弟互斥。与 codex 的刻意差异记在 docstring：codex 支持按 turn 裁剪 fork（`last_turn_id`/`before_turn_id`），agentlab 文件模型没有 turn 边界，不做。验证：/tmp/test_fork.sh 6 组全过（fork 指定 / 新文件逐字节相同 / -l 排最前且标题随源 / 不带值 fork 最近 / 不存在 id、归档 id、互斥三错误路径 / 追加后两边独立：fork 会话 17 条、源 5 条不变）；ruff + mypy 全绿 |
| 2026-12-15 | **fetch network policy：只放行公网地址（8.5 之二，本提交）**：fetch 是不审批工具，模型能把任意 URL 打向 localhost / 内网 / 云 metadata（SSRF 风险）。`fetch.py` 加第二道边界（`_reject_internal_hostname` + 重定向钩子 `_reject_internal_hop`）：字面 IP 直接判网段，域名先解析、任何一条记录在内网就拒（保守：宁可误伤）；网段写死成 `_BLOCKED_IPV4_NETWORKS` / `_BLOCKED_IPV6_NETWORKS` 两张常量表（不用 `is_private` 属性——语义随 Python 版本变过，安全边界不依赖解释器版本）；v4 拦 loopback/RFC1918/CGNAT(100.64)/link-local/0.0.0.0，v6 拦 ::1/::/ULA(fc00::/7)/fe80::/10/::ffff:0:0/96（v4-mapped 能当 v4 用，不拦就绕过）。重定向兜底用 httpx `event_hooks` request 钩子：0.28 对每一跳都 await 钩子（实测 3 跳 3 次调用），钩子里抛 ToolError 即中止该跳；钩子必须 async（AsyncClient 无条件 await，同步钩子 TypeError——实测踩到）。与 codex 的刻意差异：codex NetworkPolicy 是白名单模型（Restricted=精确域名 https 白名单）且默认 Unrestricted（企业托管），agentlab 无 config 体系，做内建**黑名单**默认全拦内网，管住「明显的、无心的」内网访问；DNS rebinding 不防（解析后建连前可能换解析结果，要自建 transport 钉死 IP，超出 8.5 目标），写进 docstring。验证：/tmp/test_fetch_network_policy.py 20 项全过（15 种内网写法含 `127.1`/`2130706433` inet_aton 简写、`::ffff:127.0.0.1` 变体 / 公网域名放行 / 钩子直调 / 本地服务器端到端拦截 / example.com 公网回归）；入口真实跑一条（模型 fetch 127.0.0.1:8000 被拦，读懂消息后主动解释并建议改 shell curl 且声明需确认）；ruff + mypy 全绿 |
| 2026-12-15 | **deny_read：沙箱挡读敏感路径（8.5 之一，本提交）**：`--ro-bind / /` 只挡写不挡读，沙箱内命令能 `cat ~/.ssh/id_rsa` 读走秘密。`sandbox.py` 加 `DEFAULT_DENY_READ_PATHS`（`.ssh`/`.aws`/`.gnupg`/`.netrc`/`.git-credentials`/`.docker/config.json`），两档沙箱都生效：目录用 `--perms 000 --tmpfs + --remount-ro` 盖空（对齐 codex `append_existing_unreadable_path_args`），文件用 `--ro-bind-data /dev/null fd`（实测 bind /dev/null 设备节点在 user namespace 里 open 报 Permission denied、tmpfs 挂文件路径会把文件变目录，bind-data 是 codex 同款）；掩码排在 workspace bind 之后（bwrap 后挂优先，home 启动时秘密不被 bind 带回来）；不存在的路径跳过、workspace 自身防御。接口升级：`build_sandbox_argv` 返回 `(argv, bind_data_fds)`，shell `_execute` spawn 时 `pass_fds` 传递、finally 关闭父进程侧 fd。与 codex 的刻意差异：codex 清单来自 config 层支持 glob，agentlab 无 config 体系做内建默认。验证：/tmp/test_deny_read.sh 7 组（home 启动时 id_rsa Permission denied / /tmp workspace 同挡 / .netrc 读 0 字节 / 不存在跳过 / 普通命令+工作区可写回归 / read-only 写拒+挡读 / danger 裸跑）；真实端到端跑通（模型拒 cat 私钥是安全意识、`ls ~/.ssh` 被 command_policy 默认问人档拦住——policy 问询层 + 沙箱物理层两层关系照常）；ruff + mypy 全绿 |
| 2026-12-15 | **架构评审 v1**　基于 `0cc9045` 完成离线复现、代码审查和分批优化方案（验收见第 5 节），同步状态快照。未改运行代码 |
| 2026-12-15 | **A 阶段数据保护**　完成 P0-1、P0-2 和 P1-7 的清理范围，真实 CLI 输出和限制见 §5.1 |
| 2026-12-17 | **B1 执行语义（本提交）**：主循环只有 `tool_use` 才执行工具，最后一步拒绝本批（P0-1）；流式解析用 `saw_done` / `received_any_choice` 区分"流坏在半路"与"完整收尾"（P1-1，`StopReason` 新增 `incomplete`）；调用 ID 空/重复拒绝执行；`end_turn`/`max_tokens`/`refusal` 带调用块时丢弃调用块只留文本入历史（否则 assistant(tool_calls) 无 tool 结果 = 非法历史）。顺手修：会话坏行（顶层形状 + ts）只跳一行不崩溃、system prompt 审批文案对齐实际语义。验证见 §5.2；ruff + mypy 全绿 |
| 2026-12-17 | **B2 context 预算（本提交）**：`fit` 改名 `compact`（`FitResult` → `CompactionResult`），检查点从 `Agent.run` 入口移到循环内——每轮发请求前检查预算，超了才压（幂等）；压缩与丢弃的保护区拆开——截断保留消息配对，正文可能丢失，覆盖全部工具消息包括最近几条；丢弃才是破坏性的，仍护住 system 与最近 8 条。入口检查删除（第一轮循环门口的检查等价且能看到 system prompt）。边界：收工前被压的超大回填以压缩版落盘，靠 output_archive 读回。验证见 §5.3；ruff + mypy 全绿 |
| 2026-12-17 | **B3 memory 生命周期（本提交）**：system prompt 第四段（记忆）从 CLI 入口挪到装配层 `_build_system_prompt` 每轮 run 重读重拼——save_memory 写盘后同一 REPL 下一轮立即可见；`_Options.system` 只含进程期固定的前三段；memory 读写路径同层。验证见 §5.4；ruff + mypy 全绿 |
| 2026-12-17 | **B4 MCP 生命周期（本提交）**：`_JsonRpcEngine.drop_abandoned` 供 HTTP writer 发送前检查——排队期间调用方超时/取消的请求清出 pending、跳过不发出（server 不再白执行）；`McpClient.connect` 以 `should_send` 回调接线，stdio 收下不用（同步写入无排队窗口）；被跳过的请求顺带清出 pending 簿（原会泄漏），`fail_all` 后队列残留同样跳过；工具超时文案改为"结果未知，请先确认现状"，不诱导重试。验证见 §5.5；ruff + mypy 全绿 |
| 2026-12-17 | **assemble.py CR 三个 🟡 修复（本提交）**：① try 提前覆盖 client 之后全部装配代码——装配路径任何一步抛错都 aclose httpx 连接池（manager 构造抛错由外层 finally 兜底，内层 finally 只负责已构造的 manager）；② `SYSTEM_PROMPT` 占位符 `{root}` 改为 `__ROOT__`，新增 `render_system_prompt` 用 `str.replace` 渲染——工作区路径含花括号不再 KeyError（CLI 调用点同步切换）；③ 文案"工具分三类（实列四行）"改为"工具分两组（内置 / MCP）"。验证：花括号路径渲染、装配两个断点抛错仍 aclose、真实 CLI 花括号工作区全链路；ruff + mypy 全绿 |
| 2026-12-18 | 拆分 CLI、提示词、MCP 和记忆存储，延迟导入主循环与模型适配器。验证见 §5.6。 |
| 2026-12-18 | 统一函数、变量和内部转换命名，Python 调用迁移与验证见 §5.7。 |
| 2026-12-20 | 能力对标项目切换至 Hermes Agent（`91dbbc20`），移除旧参考仓库。Stage 3 增加 3.7 自我改进与技能复用，下一课仍为 3.1.4。 |

### 2026-11-18 的两条调整

1. **协议方向**：从"厂商中立（Anthropic 形态）"改为**对齐 OpenAI**。理由是实际要接的是
   DeepSeek / Kimi / vLLM 这类 OpenAI 兼容服务，内部少一层翻译就少一类 bug。
   代价：以后接 Anthropic 需要反过来写适配器。
2. **讲解方式**：第一版按行号平铺讲 `types.py`，被判定"过于复杂"。改为
   "我刚写完递给你"的口吻——先说这文件干什么，再逐个说决定和代价。
   规则写进 `docs/working-agreement.md`，避免下次重犯。

### 为什么推倒重来

第一版在一次会话里生成了 12 个源文件、2100 行代码、58 个测试。**能跑，但读不懂**——文件之间互相依赖，改动一处要同时理解五处。

于是清空源码，从 `types.py` 重新开始，规则是：**一个文件讲透再写下一个，每个文件必须现场跑出真实结果。**

---

</details>

## 7. 已知问题

以下记录当前使用限制。遇到实际障碍或明确的数据风险时再评估改动。

| 范围 | 影响与使用建议 |
|---|---|
| 上下文 | 预算只估算消息。超预算时，工具正文和较早的用户指令可能丢失，保护区过大时仍会超预算。见 3.1.2。 |
| 文件与凭据 | 文件工具限制工作区路径，仍可能读到工作区内的 `.env`。Shell 沙箱不会替文件工具或 MCP 做权限判断。避免把真实密钥放在可读取的项目文件内。 |
| 项目配置 | 项目级 MCP 可以启动外部进程。只在可信工作区启用。会话面向本机单用户，按目录隔离。 |
| Shell 与网络 | bwrap 沙箱模式默认断网，没有按次放行通道，也没有额外的 seccomp 或 Landlock 策略。fetch 已检查目标与重定向，域名解析与连接目标的一致性仍有限制。 |
| 搜索和注入 | grep 扫描文件有上限，搜索未命中不代表不存在。项目指令和技能正文可能挤占消息预算。 |
| CLI 与验证 | 部分单次任务失败仍可能返回退出码 0。回归以临时脚本和 CLI 现场验证为主。此前评审没有覆盖所有中断和规则文件损坏场景。 |
| 暂缓项 | 程序化接口、批量新增交互命令和后台任务没有排期。多智能体协作先在 3.5 研究，是否实现取决于实验结果。 |
