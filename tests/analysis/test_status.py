"""Every run says how it ended, and the report counts what it left out."""

import json

import pytest

from copeca.analysis.report import generate_report
from copeca.analysis.stats import cost_per_correct
from copeca.analysis.status import classify, count_statuses, status_of
from copeca.runners.parsers.stream_json import parse_stream_json


@pytest.mark.parametrize(
    ("ended", "status"),
    [
        ({}, "ok"),
        ({"answered": False}, "empty"),
        ({"error": "timed out", "cut_off": True}, "truncated"),
        ({"error": "I could not finish", "reported_by_agent": True}, "model_error"),
        ({"error": "API Error: 529 Overloaded", "reported_by_agent": True}, "infrastructure"),
        ({"error": "Not logged in", "reported_by_agent": True}, "infrastructure"),
        ({"error": "runner exited with code 137"}, "infrastructure"),
    ],
)
def test_how_a_run_ended(ended, status):
    run = {"error": None, "reported_by_agent": False, "cut_off": False, "answered": True}
    assert classify(**(run | ended)).startswith(status)


def test_a_claude_run_stopped_at_its_cost_limit_is_cut_off():
    """Such a result event has no `result` text, only a subtype."""
    event = {"type": "result", "subtype": "error_max_budget_usd", "is_error": True}
    parsed = parse_stream_json(json.dumps(event))
    assert parsed.cut_off is True
    assert parsed.error == "error_max_budget_usd"


def test_a_record_from_before_statuses_claims_no_reason():
    assert status_of({"error": "boom"}) == "unrecorded"
    assert status_of({"error": None}) == "ok"


def test_the_score_shows_what_was_left_out_and_why():
    def record(mode, **extra):
        return {"task": "t", "mode": mode, "total_cost_usd": 0.1, "correct": True} | extra

    records = [
        record("baseline"),
        record("tool"),
        record("tool", correct=False, status="empty"),
        record("tool", error="timed out", status="truncated", correct=False),
        record("tool", error="exit 137", status="infrastructure_failure"),
    ]
    rows = [line for line in generate_report(records).splitlines() if "$" in line]
    assert [cell.strip() for cell in rows[0].split("|")][3:5] == ["1/1", "0"]
    assert "1/3" in rows[1]
    assert "| 1 infrastructure failure |" in " ".join(rows[1].split())
    assert "1 run(s) gave no answer at all" in generate_report(records)
    assert count_statuses(records)["truncated"] == 1


def test_the_same_answers_with_half_the_runs_out_of_time_score_worse():
    """The limit is part of the task, and the money was spent."""

    def record(mode, i, **extra):
        return {"task": f"t{i}", "mode": mode, "total_cost_usd": 0.1, "correct": True} | extra

    stopped = {"error": "stopped", "status": "truncated", "correct": False, "total_cost_usd": 0.3}
    records = [record("fast", i) for i in range(4)] + [record("slow", i) for i in range(2)]
    records += [record("slow", i, **stopped) for i in (2, 3)]

    assert cost_per_correct([r for r in records if r["mode"] == "fast"]) == pytest.approx(0.1)
    assert cost_per_correct([r for r in records if r["mode"] == "slow"]) == pytest.approx(0.4)
    report = generate_report(records)
    assert "2/4" in report
    assert "2 run(s) were stopped at their time, turn or cost limit (slow: 2)" in report
    assert "no known cost" not in report

    records[-1]["total_cost_usd"] = 0.0
    assert "no known cost" in generate_report(records)


def test_a_failure_from_before_statuses_stays_left_out():
    old = [{"task": "t", "mode": "m", "total_cost_usd": 0.1, "correct": True}]
    old.append({"task": "t", "mode": "m", "total_cost_usd": 9.0, "correct": False, "error": "x"})
    assert cost_per_correct(old) == pytest.approx(0.1)
