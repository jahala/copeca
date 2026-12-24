"""A run is counted once: labels, duplicates, and the size of the plan."""

from copeca.analysis.identity import (
    describe_label,
    duplicate_labels,
    next_repetition,
    planned_runs,
    run_label,
)
from copeca.analysis.report import generate_report


def record(task="t", mode="baseline", model="m", rep=0, **extra):
    return {
        "task": task,
        "mode": mode,
        "model": model,
        "repetition": rep,
        "correct": True,
        "total_cost_usd": 0.1,
        **extra,
    }


def test_a_repeated_label_is_named_with_its_count():
    records = [record(), record(rep=1), record(), record(mode="tool"), record()]
    assert duplicate_labels(map(run_label, records)) == [(("t", "baseline", "m", 0), 3)]
    assert describe_label(("t", "baseline", "m", 0)) == "t  mode=baseline  model=m  rep00"


def test_the_next_repetition_follows_the_highest_one_recorded():
    assert next_repetition([], "t", "baseline", "m") == 0
    records = [record(rep=0), record(rep=4), record(mode="tool", rep=9)]
    assert next_repetition(records, "t", "baseline", "m") == 5


def test_a_file_that_lost_runs_says_so_at_the_top_of_the_report():
    plan = {"metadata": {"planned_runs": 4}}
    records = [record(rep=i, **plan) for i in range(3)]
    assert planned_runs(records) == 4
    assert "**Incomplete:** 3 of 4 planned runs" in generate_report(records)
    assert "Incomplete" not in generate_report([*records, record(rep=3, **plan)])


def test_records_without_a_plan_make_no_claim_about_it():
    assert planned_runs([record()]) is None
    assert "Incomplete" not in generate_report([record()])
