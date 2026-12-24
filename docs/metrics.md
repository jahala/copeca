# Metrics: cost per correct answer

Copeca's headline metric is **cost per correct answer**: the expected dollar
cost before getting one right answer. Every saving or regression is judged
through this lens.

---

## Cost-per-correct definition

```
cost_per_correct = total_cost_usd / correct_count
```

`total_cost_usd` is the vendor's billed cost when the runner reports it (the real
bill — it reflects cache hits, cache TTL, service tier, and discounts), summed
across all runs in a mode. copeca also records `computed_cost_usd` (Σ tokens × the
pricing table) as a reproducible, provider-neutral cross-check; when a runner
reports no cost, the computed figure is the fallback.
`correct_count` is the number of runs where the agent got the answer right.

A mode with 100 runs at $0.10 each and 50 correct answers has a
cost-per-correct of $0.20.

---

## Each run is counted once

A run is named by its task, mode, model and repetition. Before `copeca analyze` or
`copeca compare` computes a number, it refuses a results file that holds the same run
twice, because that run's cost and verdict would weigh double. Every record from a
scenario also carries `metadata.planned_runs`, the number of runs the scenario planned.
When fewer are recorded, the report opens by saying how many, and its numbers cover
only those. `copeca verify --batch` makes both checks on a folder of artifacts, reading
each run's name from inside the artifact.

---

## How a run ended

Every record has a `status`:

| Status | Meaning | In the numbers |
|---|---|---|
| `ok` | The agent answered | Yes |
| `empty` | The agent finished without an answer | Yes, as a wrong answer unless it was an edit task |
| `truncated` | The run hit its own time, turn or cost limit | Yes, with the cost it had: a wrong answer, unless it was an edit task whose test passes |
| `model_error` | The agent reported that it failed | No |
| `infrastructure_failure` | The run never tested the agent: a crash, a login, the provider | No |

The report shows beside each mode's score how many runs were left out, and why.

A limit is part of the task. A mode that often runs out of time failed those tasks and
their cost was real, so they stay in the score. When the time limit stops a run, copeca
counts the tokens the agent had reported by then. An agent that reports its usage only at
the end leaves the cost unknown, and the report says so.

Records from before `status` was kept say only that a run failed. Those stay left out.

---

## Grading again

A grader's mistake can be larger than the effect a report claims. After a task's ground
truth or the grader is corrected, `copeca regrade results.jsonl -o regraded.jsonl` grades
the stored answers again and calls no model. It prints each mode's score both ways, the
change per task, and every answer that is newly wrong. The first file stays as it is, and
each record in the new one keeps its first verdict as `as_graded`.

An edit task keeps its verdict, because its test needs the changed code. So does a failed
run, and an answer that an earlier copeca cut at 5,000 characters.

---

## Delta: the comparison that matters

Copeca compares modes, not absolutes. The delta is:

```
delta = (experimental_cost_per_correct - baseline_cost_per_correct)
      / baseline_cost_per_correct × 100%
```

A negative delta means the experimental mode is cheaper per correct answer.
A positive delta means it is more expensive.

The delta is the first number in every copeca report. Individual mode
cost-per-correct values are shown, but the delta is the headline.

---

## Bootstrap 95% confidence interval

The interval is for the delta itself. Copeca draws the tasks again with replacement, works
out the delta of each draw, and repeats that 10,000 times. The limits are the 2.5th and
97.5th percentiles. A task brings its runs in both modes, so the unit is a task and never a
run. The draws are the same each time, so one results file always prints one report. When
some draws hold no right answer from a mode, that side has no limit.

The interval shows how far the delta could move. It does not decide whether there is a
difference: with few tasks it is too narrow. In 1,000 comparisons of a mode with its own
twin, it left out zero in 18% of them at 4 tasks and in 10% at 12
(`scripts/measure_false_claims.py`).

---

## When a report says one mode costs less

Under **The Claim**, a report says that one mode costs less only when nothing is missing:

1. **The same attempts.** Each task ran as often in one mode as in the other.
2. **A paired test.** If the modes do not differ, their labels can be swapped within a task.
   Copeca swaps them every way there is (a fixed sample of 10,000 above 12 tasks) and counts
   how often the gap is as wide as the one it saw. That share is p, and a claim needs 0.05 or
   less. With 5 tasks p cannot get there, so a claim needs at least 6.
3. **A gap wider than the noise.** The first mode is compared with itself, its odd
   repetitions against its even ones. That is the known-null pair: any gap it shows is noise.
   It needs two runs of each task, and no extra calls.

Otherwise the report says that the run does not show it, and names what is missing. In the
same comparisons of a mode with its twin, a claim was made in at most 4.4%. A true saving of
40% was found in 18% of runs with 6 tasks and in 53% with 12.

Beside the claim stand the tasks, the runs per task, and the turns and tokens each mode used.

## Right answers: what the tasks can certify

For the share of right answers, the report prints the smallest gap its tasks can certify:

```
smallest gap = sqrt(2 × ln(modes / 0.05) / tasks)
```

This is Hoeffding's bound on per-task differences. It assumes nothing about the tasks, so it
is wide: two modes need 74 tasks to certify a gap of 32 points. The report gives the gap it
saw and the worst it could be. It never says that two modes match.

---

## Why cost-per-correct is not accuracy

Accuracy alone is a trap: a tool that slashes tokens by 90% but gets the
answer wrong 20% more often can still have a worse cost-per-correct than the
baseline. The metric punishes both waste and wrongness:

| Scenario | Total cost | Correct | Cost-per-correct |
|---|---|---|---|
| Baseline | $1.00 | 8/10 | $0.125 |
| Tool (saves 90% tokens) | $0.10 | 6/10 | $0.017 |
| Tool (saves 90% tokens, 50% wrong) | $0.10 | 4/10 | $0.025 |

The third row's cost-per-correct looks great at $0.025 — but the tool is
wrong 60% of the time. This is copeca's central insight: savings that hurt
accuracy can still improve cost-per-correct. Whether that tradeoff is
acceptable depends on the use case; copeca surfaces it, it does not judge it.

---

## Token breakdown

Copeca computes cost from four token categories, each with its own price
in the runner's pricing table:

| Token type | What it counts |
|---|---|
| `input_tokens` | Prompt tokens sent to the model |
| `output_tokens` | Tokens generated by the model |
| `cache_creation_tokens` | Tokens written to the prompt cache |
| `cache_read_tokens` | Tokens read from the prompt cache |

Total cost per run:
```
total_cost_usd = input_tokens × price_input
               + output_tokens × price_output
               + cache_creation_tokens × price_cache_creation
               + cache_read_tokens × price_cache_read
```

If a runner does not report a token category, its count is zero and does not
contribute to cost. Staleness warnings fire if the pricing table is older than
30 days.

---

## Adversarial flags

Flags that highlight when a run's cost or result is suspicious. They are
computed from the parsed output — no flag means nothing suspicious was
detected.

| Flag | What it catches | How it's computed |
|---|---|---|
| `token_snowball` | The agent burns tokens on later turns far more than early ones | max per-turn tokens > num_turns × avg(first 3 turns) × factor |
| `talkative_failure` | The agent produced a lot of output but was still wrong | output_tokens > threshold AND correct == false |
| `tool_storm` | The agent called tools excessively without converging | num_tool_calls > threshold |
| `budget_exhausted` | The agent hit the cost budget before producing a result | cost >= budget AND result is missing or empty |
| `timeout` | The agent exceeded the time limit | duration_ms >= timeout_seconds × 1000 |

Thresholds are currently hardcoded; making them configurable per scenario is
planned. Flags are null (not false) when the runner doesn't provide the data
needed to compute them.

---

## References

- [architecture.md](architecture.md) §4 — data flow, adversarial flag formulas
- [engineering.md](engineering.md) §5 — benchmark correctness rules
- [README.md](../README.md) — quick-start and scenario format
