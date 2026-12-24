"""What a comparison of two modes rests on, and whether it may say one is better.

Architecture: domain. Pure functions on JSONL records, no I/O.

The unit is a task, never a run: repeating a task says more about that task and nothing
about a new one. A claim that one mode costs less needs all of these, or the report says
which one is missing: the same attempts in both modes, a paired test over tasks, and a gap
wider than the one a mode shows against itself.
"""

import itertools
import math
import random
from dataclasses import asdict, dataclass, field
from typing import Any

from copeca.analysis.contamination import filter_clean_baseline
from copeca.analysis.stats import bootstrap_ci, group_by
from copeca.analysis.status import left_out

ALPHA = 0.05  # the chance of a false claim that is accepted
MIN_TASKS = 6  # swapping modes in 5 tasks gives 32 outcomes, so p is never below 2/32
_EXACT_TASKS = 12  # up to here every swap is tried; above it, a fixed sample of them
_SAMPLED_SWAPS = 10_000
_TURNS = ("num_turns",)
_TOKENS = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")

# One task's totals in two modes: (cost, right answers) of the first, then of the second.
Pair = tuple[tuple[float, int], tuple[float, int]]


@dataclass(frozen=True)
class Arm:
    """What one mode used."""

    name: str
    runs_per_task: tuple[int, int]  # fewest, most
    turns_per_run: float | None
    tokens_per_run: float | None


@dataclass(frozen=True)
class Claim:
    """A comparison of `second` with `first`, over the tasks both ran."""

    first: Arm
    second: Arm
    tasks: int
    first_cost: float | None  # per correct answer
    second_cost: float | None
    delta_pct: float | None  # None when a mode got nothing right
    interval: tuple[float, float] | None
    p_value: float
    null_pct: float | None  # what the first mode differs from itself
    correct_gap: float  # second minus first, in shares of answers right
    certifiable: float | None
    missing: list[str] = field(default_factory=list)


def certifiable_gap(tasks: int, modes: int) -> float | None:
    """The smallest gap in the share of right answers that this many tasks can certify.

    Hoeffding's bound on the mean of per-task differences, each between -1 and 1, with the
    accepted error divided over the modes. It assumes nothing about how tasks vary, so it
    is conservative. None when the tasks certify nothing: no gap can exceed 1.
    """
    if tasks < 1:
        return None
    gap = math.sqrt(2 * math.log(modes / ALPHA) / tasks)
    return gap if gap < 1 else None


def build_claim(
    first_name: str,
    first: list[dict[str, Any]],
    second_name: str,
    second: list[dict[str, Any]],
    resamples: int = 10_000,
) -> Claim:
    """Compare two modes' records, pairing them by task."""
    a = group_by([r for r in first if not left_out(r)], "task")
    b = group_by([r for r in second if not left_out(r)], "task")
    shared = sorted(a.keys() & b.keys(), key=str)
    pairs: list[Pair] = [(_totals(a[t]), _totals(b[t])) for t in shared]

    first_cost, second_cost = _pooled([p[0] for p in pairs]), _pooled([p[1] for p in pairs])
    delta = _delta_pct(pairs)
    p_value = _swap_test(pairs)
    null = _delta_against_itself(a)
    correct_gap = (
        sum(_share_right(b[t]) - _share_right(a[t]) for t in shared) / len(shared)
        if shared
        else 0.0
    )
    return Claim(
        first=_arm(first_name, [a[t] for t in shared]),
        second=_arm(second_name, [b[t] for t in shared]),
        tasks=len(shared),
        first_cost=first_cost,
        second_cost=second_cost,
        delta_pct=delta if math.isfinite(delta) and first_cost and second_cost else None,
        interval=_interval(pairs, resamples),
        p_value=p_value,
        null_pct=null,
        correct_gap=correct_gap,
        certifiable=certifiable_gap(len(shared), modes=2),
        missing=[
            *_unmatched(first_name, a, second_name, b),
            *_unproven(first_name, len(shared), p_value, delta, null),
        ],
    )


def compare_modes(records: list[dict[str, Any]]) -> Claim | None:
    """The claim between the two modes of one run; None when it holds another number of them.

    A baseline run that used the tool under test is left out, as it is everywhere.
    """
    clean, _ = filter_clean_baseline([r for r in records if not left_out(r)])
    by_mode = group_by(clean, "mode")
    if len(by_mode) != 2:
        return None
    first, second = sorted(by_mode, key=str)
    return build_claim(str(first), by_mode[first], str(second), by_mode[second])


def claim_as_data(claim: Claim) -> dict[str, Any]:
    """The claim as plain data. A limit that does not exist is None: JSON has no infinity."""
    data = asdict(claim)
    if claim.interval is not None:
        data["interval"] = [x if math.isfinite(x) else None for x in claim.interval]
    return data


def describe_claim(claim: Claim) -> str:
    """The claim as markdown: what may be said, then what it rests on."""
    a, b = claim.first.name, claim.second.name
    lines = [_verdict(claim)]
    if claim.missing:
        lines += ["", *(f"- {reason}" for reason in claim.missing)]
    lines += [
        "",
        "| What this rests on | |",
        "|------|------|",
        "| Unit | one task, run in both modes |",
        f"| Tasks | {claim.tasks} |",
        f"| Runs per task | {a}: {_span(claim.first)}, {b}: {_span(claim.second)} |",
        "| Variation | 95% interval from resampling tasks; paired test swapping the modes "
        f"within a task, {_p_text(claim.p_value)} |",
        f"| Known-null pair | {_null_text(claim)} |",
        f"| Turns per run | {_used(claim, 'turns_per_run')} |",
        f"| Tokens per run | {_used(claim, 'tokens_per_run')} |",
        f"| Right answers | {_right_text(claim)} |",
        f"| Smallest gap in right answers {claim.tasks} tasks can certify | "
        f"{_points(claim.certifiable)} |",
    ]
    return "\n".join(lines)


def describe_certifiable(tasks: int, modes: int) -> str:
    """What a set of tasks can certify, as a sentence."""
    gap = certifiable_gap(tasks, modes)
    if gap is None:
        return (
            f"{tasks} tasks are too few to certify any gap in right answers between {modes} modes."
        )
    return (
        f"{tasks} tasks can certify a gap of {_points(gap)} in right answers between {modes} "
        "modes. A smaller gap ranks the modes and certifies nothing."
    )


# ── the numbers ────────────────────────────────────────────────────────────────


def _totals(records: list[dict[str, Any]]) -> tuple[float, int]:
    cost = sum(float(r.get("total_cost_usd") or 0.0) for r in records)
    return cost, sum(1 for r in records if r.get("correct"))


def _pooled(totals: list[tuple[float, int]]) -> float | None:
    """Cost per correct answer over many tasks; None when nothing was right."""
    right = sum(n for _, n in totals)
    return sum(cost for cost, _ in totals) / right if right else None


def _log_ratio(pairs: list[Pair]) -> float:
    """log(second / first) of cost per correct. Infinite when one mode got nothing right."""
    first, second = _pooled([p[0] for p in pairs]), _pooled([p[1] for p in pairs])
    if first == second:
        return 0.0
    if second is None or first == 0:
        return math.inf
    if first is None or second == 0:
        return -math.inf
    return math.log(second / first)


def _delta_pct(pairs: list[Pair]) -> float:
    ratio = _log_ratio(pairs)
    return math.inf if ratio == math.inf else (math.exp(ratio) - 1) * 100


def _interval(pairs: list[Pair], resamples: int) -> tuple[float, float] | None:
    """The spread of the delta itself when the tasks are drawn again."""
    if len(pairs) < 2:
        return None
    low, high, _, _ = bootstrap_ci(pairs, n_resamples=resamples, statistic=_delta_pct)
    return low, high


def _swap_test(pairs: list[Pair]) -> float:
    """How often swapping the two modes within tasks gives a gap as wide as the one seen.

    If the modes do not differ, the labels within a task are interchangeable, so the seen
    gap is one draw from these. Exact for few tasks, and it needs no shape for the costs.
    """
    if not pairs:
        return 1.0
    seen = abs(_log_ratio(pairs)) - 1e-12

    def as_wide(swaps: tuple[bool, ...]) -> bool:
        swapped = [(b, a) if s else (a, b) for (a, b), s in zip(pairs, swaps, strict=True)]
        return abs(_log_ratio(swapped)) >= seen

    if len(pairs) <= _EXACT_TASKS:
        every = list(itertools.product((False, True), repeat=len(pairs)))
        return sum(map(as_wide, every)) / len(every)
    rng = random.Random(0)
    hits = sum(as_wide(tuple(rng.random() < 0.5 for _ in pairs)) for _ in range(_SAMPLED_SWAPS))
    return (hits + 1) / (_SAMPLED_SWAPS + 1)


def _delta_against_itself(by_task: dict[Any, list[dict[str, Any]]]) -> float | None:
    """The known-null pair: a mode's odd repetitions against its even ones.

    None when no task was run twice, or when a half got nothing right.
    """
    pairs: list[Pair] = []
    for records in by_task.values():
        ordered = sorted(records, key=lambda r: int(r.get("repetition") or 0))
        half = len(ordered) // 2
        if half:
            pairs.append((_totals(ordered[: 2 * half : 2]), _totals(ordered[1 : 2 * half : 2])))
    ratio = _log_ratio(pairs) if pairs else math.inf
    return (math.exp(ratio) - 1) * 100 if math.isfinite(ratio) else None


def _share_right(records: list[dict[str, Any]]) -> float:
    return sum(1 for r in records if r.get("correct")) / len(records)


def _arm(name: str, tasks: list[list[dict[str, Any]]]) -> Arm:
    counts = [len(records) for records in tasks] or [0]
    runs = [r for records in tasks for r in records]
    return Arm(name, (min(counts), max(counts)), _mean(runs, _TURNS), _mean(runs, _TOKENS))


def _mean(runs: list[dict[str, Any]], fields: tuple[str, ...]) -> float | None:
    """Mean per run of the summed fields; None when a run does not record them."""
    if not runs or any(r.get(f) is None for r in runs for f in fields):
        return None
    return sum(float(r[f]) for r in runs for f in fields) / len(runs)


# ── what is missing ────────────────────────────────────────────────────────────


def _unmatched(
    first: str,
    a: dict[Any, list[dict[str, Any]]],
    second: str,
    b: dict[Any, list[dict[str, Any]]],
) -> list[str]:
    uneven = [
        f"{t} ({first}: {len(a.get(t, []))}, {second}: {len(b.get(t, []))})"
        for t in sorted(a.keys() | b.keys(), key=str)
        if len(a.get(t, [])) != len(b.get(t, []))
    ]
    if not uneven:
        return []
    more = f" and {len(uneven) - 3} more" if len(uneven) > 3 else ""
    return [
        f"The modes did not get the same attempts: {', '.join(uneven[:3])}{more}. "
        "Run the missing ones."
    ]


def _unproven(
    first: str, tasks: int, p_value: float, delta: float, null: float | None
) -> list[str]:
    reasons = []
    if tasks < MIN_TASKS:
        reasons.append(
            f"{tasks} task(s) are too few: the paired test needs at least {MIN_TASKS}, "
            "whatever the gap."
        )
    elif p_value > ALPHA:
        reasons.append(
            f"The paired test gives {_p_text(p_value)}, and a claim needs {ALPHA} or less."
        )
    if null is None:
        reasons.append(
            f"{first} was not measured against itself. Run each task at least twice, so the "
            "gap can be held against the noise."
        )
    elif _width(delta) <= _width(null):
        reasons.append(f"The gap is inside the noise: {first} differs from itself by {null:+.1f}%.")
    return reasons


def _width(delta_pct: float) -> float:
    """A gap's size with half and double equally far from nothing."""
    ratio = 1 + delta_pct / 100
    return abs(math.log(ratio)) if 0 < ratio < math.inf else math.inf


# ── the words ──────────────────────────────────────────────────────────────────


def _verdict(claim: Claim) -> str:
    a, b = claim.first.name, claim.second.name
    if claim.missing:
        return f"**This run does not show whether {a} or {b} costs less per correct answer.**"
    if claim.second_cost is None:
        return f"**{b} got nothing right, and {a} did.**"
    if claim.delta_pct is None:
        return f"**{a} got nothing right, and {b} did.**"
    direction = "less" if claim.delta_pct < 0 else "more"
    return f"**{b} costs {abs(claim.delta_pct):.1f}% {direction} per correct answer than {a}.**"


def _p_text(p_value: float) -> str:
    return f"p = {p_value:.3f}" if p_value >= 0.001 else "p < 0.001"


def _span(arm: Arm) -> str:
    low, high = arm.runs_per_task
    return str(low) if low == high else f"{low} to {high}"


def _null_text(claim: Claim) -> str:
    if claim.null_pct is None:
        return "none: it needs two runs of a task"
    return f"{claim.first.name} against itself: {claim.null_pct:+.1f}%"


def _used(claim: Claim, resource: str) -> str:
    def one(arm: Arm) -> str:
        value = getattr(arm, resource)
        return f"{arm.name}: {'not recorded' if value is None else f'{value:,.0f}'}"

    return f"{one(claim.first)}, {one(claim.second)}"


def _right_text(claim: Claim) -> str:
    b, gap = claim.second.name, claim.correct_gap
    seen = (
        f"{b} was right {_points(abs(gap))} {'less' if gap < 0 else 'more'} often"
        if gap
        else "no gap in these runs"
    )
    if claim.certifiable is None:
        return f"{seen}; too few tasks to bound it"
    worst = max(-1.0, gap - claim.certifiable)
    side = "less" if worst < 0 else "more"
    return f"{seen}; at worst, {b} is right {_points(abs(worst))} {side} often"


def _points(gap: float | None) -> str:
    return "none: too few tasks" if gap is None else f"{gap * 100:.0f} points"
