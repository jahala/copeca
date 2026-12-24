"""Grade stored answers again, without calling a model.

Architecture: domain. Pure functions on records and tasks, no I/O.

A grader's mistake can be larger than the effect a report claims. When a task's
ground truth or the grader itself is corrected, the stored answers are graded
again and both verdicts are kept: the first one stays on the record as
``as_graded``, however often it is graded again.
"""

import copy
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from copeca.analysis.identity import RunLabel, describe_label, run_label
from copeca.analysis.stats import cost_per_correct, group_by
from copeca.analysis.status import left_out
from copeca.config.models import EditGroundTruth, Task
from copeca.tasks.validator import GRADER_VERSION, check_correctness

# Records from before the grader version was kept hold at most this much of an answer.
_OLD_ANSWER_LIMIT = 5000


@dataclass
class Regrade:
    """The records as they stand now, and what changed."""

    records: list[dict[str, Any]] = field(default_factory=list)
    now_correct: list[RunLabel] = field(default_factory=list)
    now_wrong: list[RunLabel] = field(default_factory=list)
    kept: list[tuple[RunLabel, str]] = field(default_factory=list)


def _why_kept(record: dict[str, Any], task: Task | None) -> str | None:
    """Why a verdict stays as it is, or None when the answer can be graded again."""
    if record.get("error"):
        return "the run failed, so there is no answer"
    if task is None:
        return "its task is not in the tasks folder"
    if isinstance(task.ground_truth, EditGroundTruth):
        return "an edit task is graded by running its test on the changed code"
    if "result_text" not in record:
        return "the record holds no answer"
    versioned = "grader_version" in (record.get("metadata") or {})
    if not versioned and len(record["result_text"]) >= _OLD_ANSWER_LIMIT:
        return f"the answer was cut at {_OLD_ANSWER_LIMIT} characters when it was stored"
    return None


def regrade(records: list[dict[str, Any]], tasks: dict[str, Task]) -> Regrade:
    """Grade every stored answer against the tasks as they are now. The input is not changed."""
    result = Regrade()
    for original in records:
        record = copy.deepcopy(original)
        result.records.append(record)
        label = run_label(record)
        task = tasks.get(str(record.get("task")))
        reason = _why_kept(record, task)
        if reason is not None or task is None:
            result.kept.append((label, reason or ""))
            continue

        before = bool(record.get("correct"))
        after, detail = check_correctness(task.ground_truth, record["result_text"])
        metadata = record.setdefault("metadata", {})
        record.setdefault(
            "as_graded",
            {
                "correct": before,
                "grader_version": metadata.get("grader_version"),
                "task_version": metadata.get("task_version"),
            },
        )
        record["correct"] = after
        record["correctness_detail"] = {
            "required_strings_passed": detail.required_strings_passed,
            "all_of_passed": detail.all_of_passed,
            "forbidden_strings_passed": detail.forbidden_strings_passed,
            "test_command_passed": detail.test_command_passed,
        }
        metadata["grader_version"] = GRADER_VERSION
        metadata["graded_task_version"] = task.version
        if after != before:
            # The flag says "long and wrong", and the record does not hold the length limit.
            flags = record.get("adversarial_flags")
            if isinstance(flags, dict) and "talkative_failure" in flags:
                flags["talkative_failure"] = False if after else None
            (result.now_correct if after else result.now_wrong).append(label)
    return result


def _score(records: list[dict[str, Any]]) -> str:
    valid = [r for r in records if not left_out(r)]
    cpc = cost_per_correct(valid)
    cost = f"${cpc:.4f}" if cpc is not None else "n/a (0 correct)"
    return f"{sum(1 for r in valid if r.get('correct'))}/{len(valid)} correct, {cost} per correct"


def describe_regrade(before: list[dict[str, Any]], result: Regrade) -> str:
    """The regrade as text: each mode's score both ways, then each correction and its effect."""
    lines = [f"Regraded with grader version {GRADER_VERSION}.", ""]
    old, new = group_by(before, "mode"), group_by(result.records, "mode")
    for mode in sorted(old, key=str):
        lines.append(f"{mode}: as graded {_score(old[mode])}; regraded {_score(new[mode])}")

    changes = [(label, 1) for label in result.now_correct]
    changes += [(label, -1) for label in result.now_wrong]
    if changes:
        lines += ["", "Change in correct answers, by task and mode:"]
        net: Counter[tuple[str, str]] = Counter()
        for (task, mode, _model, _rep), step in changes:
            net[(task, mode)] += step
        lines += [f"  {task}  mode={mode}  {n:+d}" for (task, mode), n in sorted(net.items())]
    else:
        lines += ["", "No verdict changed."]
    if result.now_wrong:
        lines += ["", f"Newly wrong ({len(result.now_wrong)}):"]
        lines += [f"  {describe_label(label)}" for label in sorted(result.now_wrong)]
    if result.kept:
        lines += ["", f"Not graded again ({len(result.kept)}), so the first verdict stands:"]
        reasons = Counter(reason for _, reason in result.kept)
        lines += [f"  {n}: {reason}" for reason, n in sorted(reasons.items())]
    return "\n".join(lines)
