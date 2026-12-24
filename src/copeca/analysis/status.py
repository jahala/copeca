"""How each run ended, in one word, so an excluded run is never excluded in silence.

Architecture: domain. Pure functions, no I/O.
"""

from collections import Counter
from typing import Any

OK = "ok"  # the agent answered, and the answer was graded
EMPTY = "empty"  # the agent finished and said nothing; graded as it stands
TRUNCATED = "truncated"  # stopped at the run's own time, turn or cost limit; an attempt
MODEL_ERROR = "model_error"  # the agent reported that it failed
INFRASTRUCTURE = "infrastructure_failure"  # the run never tested the agent
UNRECORDED = "unrecorded"  # failed before copeca recorded how

# Ways to end that say nothing about whether the mode can do the task. A run stopped at a
# limit is not among them: the limit is part of the task, and its cost was real.
_LEFT_OUT = (MODEL_ERROR, INFRASTRUCTURE, UNRECORDED)

# Signs that the provider or the login failed, in an error the agent passed on.
_INFRASTRUCTURE_SIGNS = (
    "api error",
    "overloaded",
    "rate limit",
    "not logged in",
    "please run /login",
    "credit balance",
    "authentication",
    "not authenticated",
)


def classify(*, error: str | None, reported_by_agent: bool, cut_off: bool, answered: bool) -> str:
    """The status of a run that just ended.

    Args:
        error: What went wrong, or None when nothing did.
        reported_by_agent: The agent itself reported the error in its output.
        cut_off: The run hit its own time, turn or cost limit.
        answered: The agent left something to grade.
    """
    if cut_off:
        return TRUNCATED
    if error is not None:
        lower = error.lower()
        if reported_by_agent and not any(sign in lower for sign in _INFRASTRUCTURE_SIGNS):
            return MODEL_ERROR
        return INFRASTRUCTURE
    return OK if answered else EMPTY


def status_of(record: dict[str, Any]) -> str:
    """A record's status. Records from before statuses were kept say only whether they failed."""
    status = record.get("status")
    if isinstance(status, str):
        return status
    return UNRECORDED if record.get("error") else OK


def left_out(record: dict[str, Any]) -> bool:
    """True when a run is kept out of every score."""
    return status_of(record) in _LEFT_OUT


def count_statuses(records: list[dict[str, Any]]) -> dict[str, int]:
    """How many runs ended each way, by status name."""
    return dict(sorted(Counter(map(status_of, records)).items()))


def describe_counts(counts: dict[str, int]) -> str:
    """Counts as text, such as "2 infrastructure failure, 1 truncated"; "0" when there are none."""
    return ", ".join(f"{n} {status.replace('_', ' ')}" for status, n in counts.items()) or "0"
