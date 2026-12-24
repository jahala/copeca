"""How often would a report claim a difference that is not there?

Compares a mode with its own twin many times over, and with one that truly costs 40% less.
Calls no model. docs/metrics.md quotes its output.

    python scripts/measure_false_claims.py 4 6 10 12

Each task runs twice per mode. Costs differ between tasks (log-normal, sigma 0.8) and between
runs (sigma 0.4), and 80% of answers are right.
"""

import random
import sys

from copeca.analysis.claim import ALPHA, Claim, build_claim

COMPARISONS = 1000


def compare(rng: random.Random, tasks: int, saving: float) -> Claim:
    """One comparison of a mode with another that costs `saving` less."""
    base = [rng.lognormvariate(-1, 0.8) for _ in range(tasks)]

    def arm(factor: float) -> list[dict[str, object]]:
        return [
            {
                "task": f"t{t}",
                "repetition": rep,
                "total_cost_usd": base[t] * factor * rng.lognormvariate(0, 0.4),
                "correct": rng.random() < 0.8,
            }
            for t in range(tasks)
            for rep in range(2)
        ]

    return build_claim("a", arm(1.0), "b", arm(1.0 - saving), resamples=400)


def main(sizes: list[int]) -> None:
    print("tasks  interval leaves out 0  p <= 0.05  claims made  finds a true 40% saving")
    for tasks in sizes:
        rng = random.Random(tasks)
        twins = [compare(rng, tasks, 0.0) for _ in range(COMPARISONS)]
        savings = [compare(rng, tasks, 0.4) for _ in range(COMPARISONS)]
        shares = (
            sum(c.interval is not None and not c.interval[0] <= 0 <= c.interval[1] for c in twins),
            sum(c.p_value <= ALPHA for c in twins),
            sum(not c.missing for c in twins),
            sum(not c.missing for c in savings),
        )
        cells = [f"{s / COMPARISONS:.1%}" for s in shares]
        print(f"{tasks:5}  {cells[0]:>21}  {cells[1]:>9}  {cells[2]:>11}  {cells[3]:>23}")


if __name__ == "__main__":
    main([int(size) for size in sys.argv[1:]] or [4, 6, 10, 12])
