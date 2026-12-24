"""Run identity — each planned run is counted once.

Architecture: domain. Pure functions on JSONL records, no I/O.

A run's label is (task, mode, model, repetition). Two records under one label
mean one run was counted twice, and cost per correct would be a wrong number.
Duplicates are looked for before the count, because a duplicate can make up for
a missing run and satisfy the count.
"""

from collections import Counter
from collections.abc import Iterable
from typing import Any

RunLabel = tuple[str, str, str, int]


def run_label(record: dict[str, Any]) -> RunLabel:
    """The label a run is counted under."""
    return (
        str(record.get("task", "unknown")),
        str(record.get("mode", "unknown")),
        str(record.get("model", "unknown")),
        int(record.get("repetition", 0)),
    )


def describe_label(label: RunLabel) -> str:
    """One label as text, the way every command prints it."""
    task, mode, model, rep = label
    return f"{task}  mode={mode}  model={model}  rep{rep:02d}"


def duplicate_labels(labels: Iterable[RunLabel]) -> list[tuple[RunLabel, int]]:
    """Every label that occurs more than once, with its count, in sorted order."""
    return sorted((label, n) for label, n in Counter(labels).items() if n > 1)


def next_repetition(records: list[dict[str, Any]], task: str, mode: str, model: str) -> int:
    """The first repetition number after those already recorded for this task, mode and model."""
    used = [rep for t, m, mo, rep in map(run_label, records) if (t, m, mo) == (task, mode, model)]
    return max(used, default=-1) + 1


def planned_runs(records: list[dict[str, Any]]) -> int | None:
    """How many runs the scenario planned, or None when the records do not say."""
    plans = [
        planned
        for r in records
        if isinstance(planned := (r.get("metadata") or {}).get("planned_runs"), int)
    ]
    return max(plans, default=None)
