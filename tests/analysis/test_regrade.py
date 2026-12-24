"""Stored answers are graded again without a model, and the first verdict is kept."""

import copy

from copeca.analysis.regrade import describe_regrade, regrade
from copeca.config.models import (
    Category,
    ComprehensionGroundTruth,
    Difficulty,
    EditGroundTruth,
    Language,
    Task,
    TaskType,
)
from copeca.tasks.validator import GRADER_VERSION


def task(name="t", truth=None, version=2):
    truth = truth or ComprehensionGroundTruth(required_strings=["Matcher"])
    edit = isinstance(truth, EditGroundTruth)
    return Task(
        name=name,
        source="test",
        repo="r",
        type=TaskType.edit if edit else TaskType.comprehension,
        category=Category.fix if edit else Category.locate,
        language=Language.rust,
        difficulty=Difficulty.easy,
        prompt="p",
        version=version,
        ground_truth=truth,
        **({"mutations": [{"file": "a", "find": "x", "replace": "y"}]} if edit else {}),
    )


def record(text, correct, *, rep=0, mode="baseline", name="t", **extra):
    return {
        "task": name,
        "mode": mode,
        "model": "m",
        "repetition": rep,
        "result_text": text,
        "correct": correct,
        "total_cost_usd": 0.1,
        "metadata": {"task_version": 1, "grader_version": GRADER_VERSION},
    } | extra


def test_verdicts_follow_the_corrected_task_and_the_first_ones_stay():
    records = [
        record("the Matcher trait", False, rep=0),  # wrongly marked wrong
        record("no idea", True, rep=1),  # wrongly marked right
        record("Matcher", True, rep=2),
    ]
    untouched = copy.deepcopy(records)

    result = regrade(records, {"t": task()})

    assert records == untouched
    assert [r["correct"] for r in result.records] == [True, False, True]
    assert result.now_correct == [("t", "baseline", "m", 0)]
    assert result.now_wrong == [("t", "baseline", "m", 1)]
    assert result.records[0]["as_graded"] == {
        "correct": False,
        "grader_version": GRADER_VERSION,
        "task_version": 1,
    }
    assert result.records[0]["metadata"]["graded_task_version"] == 2

    again = regrade(result.records, {"t": task(version=3)})
    assert again.records[0]["as_graded"]["correct"] is False
    assert again.records[0]["metadata"]["graded_task_version"] == 3


def test_what_cannot_be_graded_again_keeps_its_verdict_and_says_why():
    old = {"metadata": {"task_version": 1}}
    records = [
        record("", False, rep=0, error="exit 1"),
        record("x", True, rep=1, name="gone"),
        record("x", True, rep=2, name="edit"),
        record("x" * 5000, True, rep=3, **old),
        record("x" * 4999, True, rep=4, **old),
    ]
    edit = task("edit", EditGroundTruth(test_command=["true"]))

    result = regrade(records, {"t": task(), "edit": edit})

    assert [label[3] for label, _ in result.kept] == [0, 1, 2, 3]
    assert [r["correct"] for r in result.records] == [False, True, True, True, False]
    text = describe_regrade(records, result)
    for reason in ("the run failed", "not in the tasks folder", "an edit task", "cut at 5000"):
        assert reason in text


def test_the_text_shows_both_scores_the_effect_and_the_newly_wrong():
    records = [
        record("Matcher", False, rep=0, mode="tool"),
        record("Matcher", False, rep=1, mode="tool"),
        record("nothing", True, rep=0),
    ]
    text = describe_regrade(records, regrade(records, {"t": task()}))
    assert "tool: as graded 0/2 correct, n/a (0 correct) per correct; regraded 2/2" in text
    assert "t  mode=tool  +2" in text
    assert "t  mode=baseline  -1" in text
    assert "Newly wrong (1):\n  t  mode=baseline  model=m  rep00" in text


def test_long_and_wrong_is_cleared_when_right_and_unknown_when_newly_wrong():
    flags = {"adversarial_flags": {"talkative_failure": True}}
    calm = {"adversarial_flags": {"talkative_failure": False}}
    records = [record("Matcher", False, rep=0, **flags), record("none", True, rep=1, **calm)]
    after = regrade(records, {"t": task()}).records
    assert [r["adversarial_flags"]["talkative_failure"] for r in after] == [False, None]
