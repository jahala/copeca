"""A claim that one mode is better carries what it rests on, or is not made."""

import math
import random

import pytest

from copeca.analysis.claim import build_claim, certifiable_gap, describe_claim
from copeca.analysis.compare import compare_runs
from copeca.analysis.report import generate_report


def _run(task: str, mode: str, cost: float, correct: bool = True, rep: int = 0) -> dict:
    return {
        "task": task,
        "mode": mode,
        "model": "m",
        "repetition": rep,
        "total_cost_usd": cost,
        "correct": correct,
        "num_turns": 4,
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 0,
    }


def _arm(mode: str, cost: float, tasks: int = 8, reps: int = 2) -> list[dict]:
    """Runs whose costs wobble by 2% between repetitions."""
    return [
        _run(f"t{t}", mode, cost * (1 + t / 10) * (1.02 if rep % 2 else 1.0), rep=rep)
        for t in range(tasks)
        for rep in range(reps)
    ]


class TestCertifiableGap:
    @pytest.mark.parametrize(("tasks", "gap"), [(32, 0.51), (296, 0.17)])
    def test_reproduces_the_published_bound_for_three_candidates(self, tasks, gap):
        assert certifiable_gap(tasks, modes=3) == pytest.approx(gap, abs=0.005)

    def test_too_few_tasks_certify_nothing(self):
        assert certifiable_gap(7, modes=2) is None  # the bound passes 100 points
        assert certifiable_gap(0, modes=2) is None
        assert certifiable_gap(8, modes=2) is not None


class TestTheIntervalBelongsToTheHeadline:
    def test_one_dear_task_cannot_leave_the_headline_outside_its_interval(self):
        a = [_run(f"t{i}", "a", 0.10) for i in range(4)] + [_run("dear", "a", 5.0)]
        b = [_run(f"t{i}", "b", 0.14) for i in range(4)] + [_run("dear", "b", 3.0)]
        claim = build_claim("a", a, "b", b)
        low, high = claim.interval
        assert claim.delta_pct == pytest.approx(-34.07, abs=0.01)
        assert low <= claim.delta_pct <= high

    def test_the_same_results_print_the_same_report(self):
        rng = random.Random(3)
        records = [
            _run(f"t{t}", mode, rng.uniform(0.1, 0.9)) for t in range(15) for mode in ("a", "b")
        ]
        assert generate_report(records) == generate_report(records)

    def test_a_task_nobody_solved_still_counts_its_cost(self):
        a = [_run("t1", "a", 1.0), _run("t2", "a", 1.0)]
        b = [_run("t1", "b", 1.0), _run("t2", "b", 1.0, correct=False)]
        claim = build_claim("a", a, "b", b)
        assert claim.delta_pct == pytest.approx(100.0)
        assert claim.interval[1] == math.inf  # a resample may hold no right answer from b


class TestWhatMayBeSaid:
    def test_a_clear_saving_is_claimed(self):
        claim = build_claim("a", _arm("a", 1.0), "b", _arm("b", 0.6))
        assert claim.missing == []
        assert claim.p_value <= 0.05
        assert "**b costs 40.0% less per correct answer than a.**" in describe_claim(claim)

    def test_five_tasks_can_never_carry_a_claim(self):
        claim = build_claim("a", _arm("a", 1.0, tasks=5), "b", _arm("b", 0.1, tasks=5))
        assert any("too few" in reason for reason in claim.missing)
        assert "does not show" in describe_claim(claim)

    def test_one_run_per_task_has_no_noise_floor_and_no_claim(self):
        claim = build_claim("a", _arm("a", 1.0, reps=1), "b", _arm("b", 0.6, reps=1))
        assert claim.null_pct is None
        assert any("against itself" in reason for reason in claim.missing)

    def test_a_gap_inside_the_noise_is_not_claimed(self):
        # a differs from itself by 50% between repetitions; b is 5% cheaper on every task.
        def noisy(mode: str, cost: float) -> list[dict]:
            return [
                _run(f"t{t}", mode, cost * (1.5 if r else 1.0), rep=r)
                for t in range(8)
                for r in range(2)
            ]

        claim = build_claim("a", noisy("a", 1.0), "b", noisy("b", 0.95))
        assert claim.p_value <= 0.05
        assert claim.null_pct == pytest.approx(50.0)
        assert any("noise" in reason for reason in claim.missing)

    def test_uneven_attempts_are_named_and_stop_the_claim(self):
        claim = build_claim("a", _arm("a", 1.0), "b", _arm("b", 0.6)[1:])
        assert any("t0" in reason for reason in claim.missing)

    def test_a_task_only_one_mode_ran_is_named_and_left_out_of_the_gap(self):
        extra = _arm("a", 1.0) + [_run("only_a", "a", 900.0)]
        claim = build_claim("a", extra, "b", _arm("b", 0.6))
        assert claim.delta_pct == pytest.approx(-40.0)
        assert any("only_a" in reason for reason in claim.missing)

    def test_failed_runs_are_not_attempts(self):
        failed = {**_run("t0", "b", 0.0, correct=False), "error": "boom"}
        claim = build_claim("a", _arm("a", 1.0), "b", [*_arm("b", 0.6), failed])
        assert claim.missing == []

    def test_equal_scores_are_never_called_a_match(self):
        text = describe_claim(build_claim("a", _arm("a", 1.0), "b", _arm("b", 0.6)))
        assert "match" not in text.lower()
        assert "at worst, b is right 96 points less often" in text


class TestFalseClaims:
    def test_two_modes_that_do_not_differ_are_called_different_at_most_as_often_as_promised(self):
        """300 comparisons of a mode with its own twin: 5% may pass the test, not more."""
        rng = random.Random(11)
        passed = 0
        for _ in range(300):
            arms = {}
            for mode in ("a", "b"):
                arms[mode] = [
                    _run(f"t{t}", mode, (t + 1) * rng.lognormvariate(0, 0.5), rng.random() < 0.8, r)
                    for t in range(8)
                    for r in range(2)
                ]
            passed += build_claim("a", arms["a"], "b", arms["b"], resamples=50).p_value <= 0.05
        assert passed / 300 <= 0.08  # 5% plus the spread of 300 draws


class TestInTheReport:
    def test_the_report_prints_every_part_of_the_record(self):
        report = generate_report(_arm("a", 1.0) + _arm("b", 0.6))
        for part in (
            "Unit",
            "Tasks",
            "Runs per task",
            "Variation",
            "Known-null pair",
            "Turns per run",
            "Tokens per run",
            "Smallest gap",
        ):
            assert part in report, part

    def test_three_modes_still_learn_what_their_tasks_can_certify(self):
        report = generate_report(
            _arm("a", 1.0, tasks=32) + _arm("b", 1.0, tasks=32) + _arm("c", 1.0, tasks=32)
        )
        assert "32 tasks can certify a gap of 51 points" in report

    def test_two_modes_read_the_certifiable_gap_once(self):
        report = generate_report(_arm("a", 1.0) + _arm("b", 0.6))
        assert "Smallest gap in right answers 8 tasks can certify" in report
        assert "tasks can certify a gap of" not in report

    def test_a_tiny_p_is_never_printed_as_zero(self):
        text = describe_claim(build_claim("a", _arm("a", 1.0, 20), "b", _arm("b", 0.5, 20)))
        assert "p < 0.001" in text
        assert "p = 0.000" not in text

    def test_equal_scores_say_no_gap_was_seen(self):
        text = describe_claim(build_claim("a", _arm("a", 1.0), "b", _arm("b", 0.6)))
        assert "no gap in these runs" in text


class TestInCompare:
    def test_two_runs_of_one_mode_get_the_same_record(self):
        text = compare_runs(_arm("x", 1.0), _arm("x", 0.6))
        assert "**after costs 40.0% less per correct answer than before.**" in text

    def test_each_mode_both_files_hold_is_compared_on_its_own(self):
        before = _arm("x", 1.0) + _arm("y", 1.0)
        after = _arm("x", 0.6) + _arm("y", 1.0)
        text = compare_runs(before, after)
        assert text.index("### x") < text.index("after costs 40.0% less") < text.index("### y")
        assert text.count("does not show whether") == 1


class TestNoDeltaToShow:
    def test_modes_that_share_no_task_have_no_delta(self):
        report = generate_report([_run("t1", "a", 1.0), _run("t2", "b", 0.5)])
        assert "**Delta:** n/a — no task was run in both modes" in report

    def test_the_mode_without_a_recorded_cost_is_the_one_named(self):
        report = generate_report([_run("t1", "a", 1.0), _run("t1", "b", 0.0)])
        assert "**Delta:** n/a — b has no recorded cost" in report
