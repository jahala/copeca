"""Every run says how it ended, and the report counts what it left out."""

import json

import pytest

from copeca.analysis.report import generate_report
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
        record("tool", error="timed out", status="truncated"),
        record("tool", error="exit 137", status="infrastructure_failure"),
    ]
    rows = [line for line in generate_report(records).splitlines() if "$" in line]
    assert [cell.strip() for cell in rows[0].split("|")][3:5] == ["1/1", "0"]
    assert "1/2" in rows[1]
    assert "1 infrastructure failure, 1 truncated" in rows[1]
    assert "1 run(s) gave no answer at all" in generate_report(records)
    assert count_statuses(records)["truncated"] == 1
