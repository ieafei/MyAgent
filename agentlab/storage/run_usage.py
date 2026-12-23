"""文件 12：运行用量（每次运行一行，能汇总）。

解决的问题：一次运行到底花了多少——几步、多少 token、命中多少缓存、多久、成没成。
这事现在只在结尾打一行（`cli.py` 的 `_render`），进程一退就没了：`:sessions` 能看出
"聊过什么"，看不出"花了多少"；连着用几天，"这周一共花多少 / 平均几步才完成"无从查起。

**不解决**：定价（价格表会过期，把单价硬编码进来，用量迟早开始撒谎，宁可只记 token
让人自己乘）；并发写（单进程单 REPL 天然串行）。

**为什么不一个会话一个用量文件**：用量最常被问的是"这段日子一共花了多少"，那是**跨会话**
的问题；拆成 `run_usage/<session_id>.jsonl` 之后，回答它要扫整个目录、逐个打开。会话 id 因此
是**一行里的一个字段**，按会话看只是加个筛选（`records_of_session`），数据只有一份，
不存在两份账对不上的情况。拆文件唯一的好处是"删会话时顺手删账"，那是隐私需求，现在没有。

两样东西：

- `AgentRunRecord` —— 一次运行的账，一条记录，**不碰磁盘**，脚本里能直接造；
- `AgentRunUsage` —— 用量文件：一次运行一行、只追加；`records()` 读回，`summary()` 汇总。

位置和会话目录并列：`~/.agentlab/run_usage.jsonl`，`AGENTLAB_RUN_USAGE` 可覆盖（验证脚本不该
往真实的账里灌假数据）。汇总本身是纯函数（`_records_to_summary`），所以"数算得对不对"
可以不碰磁盘直接验。

**失败也要记，而且更该记。** 钱是在失败之前花掉的（步数用尽、第 3 步鉴权挂掉），
只记成功就看不见"哪种失败最费钱"。代价是失败路径拿不到 `Usage`——异常抛出去时没有
`Completion` 回来——那几个字段只能记 0。所以汇总里的 token 是**下限**，这里写清楚，
不装作准确。

命名（2026-12-01 按 review 改）：字段一律写全（`success` 而不是 `ok`，`step_count` 而不是
`steps`）；转换函数一律模块级 `_源_to_目标`（`_record_to_json_line`），不写成
`AgentRunRecord.from_record` 这类夹具。规则见 `docs/working-agreement.md` 第 10 节。
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..core.textutil import flatten_and_clip
from ..core.types import AgentResult, Usage
from .jsonl import append_lines, iter_lines

log = logging.getLogger(__name__)

DEFAULT_PATH = Path.home() / ".agentlab" / "run_usage.jsonl"
"""默认用量路径。环境变量 `AGENTLAB_RUN_USAGE` 优先于它（验证脚本与临时试用）。"""

PATH_ENV = "AGENTLAB_RUN_USAGE"

PROMPT_LIMIT = 120
"""记录里保留任务开头的长度。只为了"这是哪一次"，全文在会话文件里，不复述。"""


@dataclass(frozen=True, slots=True)
class AgentRunRecord:
    """一次运行的账。

    `stop_reason` 一个字段两种含义：成功时是 `StopReason`（`end_turn` / `tool_use` …），
    失败时是异常类名（`StepLimitError` / `AuthError` …），靠 `success` 区分。合并是因为
    汇总时要按"怎么结束的"分组——分成两个字段，读的人每次都得先看 `success` 才知道该读哪个。

    `usage` 失败时是全 0：异常路径上没有 `Completion`，账确实没回来（见模块开头的说明）。
    """

    session_id: str
    prompt: str
    step_count: int
    usage: Usage
    elapsed_ms: int
    stop_reason: str
    success: bool = True
    model: str = ""
    started_at: float = field(default_factory=time.time)


def _agent_result_to_record(
    agent_result: AgentResult,
    *,
    session_id: str,
    prompt: str,
    elapsed_ms: int,
) -> AgentRunRecord:
    """跑完了：账直接抄 `AgentResult`。

    它的 `usage` 已经是所有轮次之和、`steps` 是真实步数，所以这里只做搬运，
    不重新累加——重新算一遍就等于有第二份账，迟早对不上。
    """
    return AgentRunRecord(
        session_id=session_id,
        prompt=flatten_and_clip(prompt, PROMPT_LIMIT),
        step_count=agent_result.steps,
        usage=agent_result.usage,
        elapsed_ms=elapsed_ms,
        stop_reason=str(agent_result.stop_reason),
        model=agent_result.model,
    )


def _error_to_record(
    error: BaseException,
    *,
    session_id: str,
    prompt: str,
    elapsed_ms: int,
    step_count: int = 0,
) -> AgentRunRecord:
    """跑挂了：记下错误类型、已经走了几步、花了多久；token 记 0。

    `step_count` 由调用方传而不是在这里从异常里翻：`StepLimitError` 自己带真实步数，
    其他异常没有，靠 `getattr` 猜一会儿就会猜出一个假的 0 和真的 0 混在一起。
    """
    return AgentRunRecord(
        session_id=session_id,
        prompt=flatten_and_clip(prompt, PROMPT_LIMIT),
        step_count=step_count,
        usage=Usage(),
        elapsed_ms=elapsed_ms,
        stop_reason=type(error).__name__,
        success=False,
    )


# ---------------------------------------------------------------------------
# 转换：AgentRunRecord ⇄ 用量文件里的一行 JSON
#
# 命名沿用 `源_to_目标`（`session.py` 定下的规矩）：这里的目标是"文件里的一行"。
# 存扁平结构而不是嵌套：`grep '"success": false'` 一下就能捞出所有失败，不用先搞懂层级。
# 字段名写全（`input_tokens` 而不是 `in`）：用量要能一眼读懂，省几个字符不值。
# ---------------------------------------------------------------------------


def _record_to_json_line(run_record: AgentRunRecord) -> dict[str, object]:
    """一条记录 → 用量文件里的一行。"""
    return {
        "type": "run",
        "started_at": run_record.started_at,
        "session_id": run_record.session_id,
        "prompt": run_record.prompt,
        "step_count": run_record.step_count,
        "stop_reason": run_record.stop_reason,
        "success": run_record.success,
        "model": run_record.model,
        "input_tokens": run_record.usage.input_tokens,
        "output_tokens": run_record.usage.output_tokens,
        "cached_input_tokens": run_record.usage.cached_input_tokens,
        "elapsed_ms": run_record.elapsed_ms,
    }


def _json_line_to_record(line_value: object) -> AgentRunRecord:
    """一行 → 一条记录。缺字段抛 `KeyError`、类型不对抛 `ValueError`，由读的一方当坏行处理。

    不做"缺了就填默认值"的宽容：这文件只有我们自己写，缺字段说明文件被改过或者
    格式换过版本，静默补 0 会算出一份看起来正常的错账。
    """
    if not isinstance(line_value, dict):
        raise ValueError(f"记录不是对象：{line_value!r}")
    if line_value.get("type") != "run":
        raise ValueError(f"未知记录类型 {line_value.get('type')!r}")
    return AgentRunRecord(
        session_id=str(line_value["session_id"]),
        prompt=str(line_value["prompt"]),
        step_count=int(line_value["step_count"]),
        usage=Usage(
            input_tokens=int(line_value["input_tokens"]),
            output_tokens=int(line_value["output_tokens"]),
            cached_input_tokens=int(line_value["cached_input_tokens"]),
        ),
        elapsed_ms=int(line_value["elapsed_ms"]),
        stop_reason=str(line_value["stop_reason"]),
        success=bool(line_value["success"]),
        model=str(line_value["model"]),
        started_at=float(line_value["started_at"]),
    )


@dataclass(frozen=True, slots=True)
class AgentRunSummary:
    """一组运行的汇总。**只有数字，不带格式**——怎么打是 cli 的事（`_print_stats`）。"""

    run_count: int = 0
    failure_count: int = 0
    step_count: int = 0
    usage: Usage = Usage()
    elapsed_ms: int = 0

    @property
    def success_count(self) -> int:
        return self.run_count - self.failure_count

    @property
    def average_steps(self) -> float:
        """平均走几步。0 次运行返回 0，不为除零抛异常——空用量也该能显示。"""
        return self.step_count / self.run_count if self.run_count else 0.0

    @property
    def average_elapsed_ms(self) -> int:
        return int(self.elapsed_ms / self.run_count) if self.run_count else 0

    @property
    def cache_hit_rate(self) -> float:
        """输入 token 里命中缓存的比例（0..1）。没有输入时返回 0。

        分母用 `input_tokens` 而不是 `uncached + cached`：`cached_input_tokens` 本来就
        包含在 `input_tokens` 里（见 `types.Usage` 的说明），再加一遍会算出大于 1 的比例。
        """
        if not self.usage.input_tokens:
            return 0.0
        return self.usage.cached_input_tokens / self.usage.input_tokens


def _records_to_summary(run_records: Sequence[AgentRunRecord]) -> AgentRunSummary:
    """把一组记录数成一份汇总。纯函数：不读盘、不抛异常，空列表也给得出结果。"""
    total_usage = Usage()
    step_count = failure_count = elapsed_ms = 0
    for run_record in run_records:
        if not run_record.success:
            failure_count += 1
        step_count += run_record.step_count
        elapsed_ms += run_record.elapsed_ms
        total_usage = total_usage + run_record.usage
    return AgentRunSummary(
        run_count=len(run_records),
        failure_count=failure_count,
        step_count=step_count,
        usage=total_usage,
        elapsed_ms=elapsed_ms,
    )


class AgentRunUsage:
    """用量文件：一次运行一行，只追加。

    没有 `delete` / `rewrite`：用量的价值在于事后能查，能改的用量迟早会被改成
    想要的样子。要清空就直接删文件，那是一个看得见的动作。
    """

    def __init__(self, path: str | Path | None = None) -> None:
        usage_file_path = path or os.environ.get(PATH_ENV) or DEFAULT_PATH
        self.path = Path(usage_file_path).expanduser()

    def append_record(self, record: AgentRunRecord) -> None:
        """追加一条已经造好的记录。目录不存在就建；**写盘失败抛 `OSError`**。

        这里不吞异常：账没写成却继续跑，用户会以为有记录。提示与否由调用方决定
        （`cli.py` 的做法是打印一句、不中断，和会话落盘同一个口径）。
        """
        append_lines(self.path, [_record_to_json_line(record)])

    def append_result(
        self,
        result: AgentResult,
        *,
        session_id: str,
        prompt: str,
        elapsed_ms: int,
    ) -> None:
        """跑完了：抄 `AgentResult` 记一条。"""
        self.append_record(
            _agent_result_to_record(
                result, session_id=session_id, prompt=prompt, elapsed_ms=elapsed_ms
            )
        )

    def append_error(
        self,
        error: BaseException,
        *,
        session_id: str,
        prompt: str,
        elapsed_ms: int,
        step_count: int = 0,
    ) -> None:
        """跑挂了：记一条 `success=False`，token 记 0（见模块开头的"下限"说明）。"""
        self.append_record(
            _error_to_record(
                error,
                session_id=session_id,
                prompt=prompt,
                elapsed_ms=elapsed_ms,
                step_count=step_count,
            )
        )

    def get_all_records(self) -> list[AgentRunRecord]:
        """读回全部记录，最近的在前。"""
        return self._read_records(session_id=None)

    def get_session_records(self, session_id: str) -> list[AgentRunRecord]:
        """只读某个会话的记录，最近的在前。"""
        return self._read_records(session_id=session_id)

    def get_overall_summary(self) -> AgentRunSummary:
        """全部记录的汇总。"""
        return _records_to_summary(self.get_all_records())

    def get_session_summary(self, session_id: str) -> AgentRunSummary:
        """某个会话的汇总。"""
        return _records_to_summary(self.get_session_records(session_id))

    def _read_records(self, *, session_id: str | None) -> list[AgentRunRecord]:
        """读文件并过滤。`session_id=None` 表示全部——只在内部用，公开入口是两个有名字的方法。

        坏行跳过而不是整体失败：和 `session.py` 同一条理由——进程被 kill 时最后一行
        大概率是半截 JSON，那是常态而不是异常。
        """
        matching_run_records: list[AgentRunRecord] = []
        for json_line in iter_lines(self.path):
            try:
                run_record = _json_line_to_record(json.loads(json_line))
            except KeyError as error:
                log.warning("[run_usage] 跳过旧格式行：缺少字段 %s", error)
                continue
            except (ValueError, TypeError) as error:
                log.warning("[run_usage] 跳过坏行：%s", error)
                continue
            if session_id is None or run_record.session_id == session_id:
                matching_run_records.append(run_record)
        matching_run_records.sort(key=lambda run_record: run_record.started_at, reverse=True)
        return matching_run_records


__all__ = ["DEFAULT_PATH", "AgentRunUsage", "AgentRunRecord", "AgentRunSummary"]
