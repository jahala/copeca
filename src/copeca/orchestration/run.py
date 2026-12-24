"""Single-run orchestrator — the atomic unit of copeca measurement.

Architecture: orchestration layer. Coordinates domain + adapters.
Depends on port interfaces (BaseRunner), never on concrete adapters.
The orchestrator returns a record dict; the CLI caller persists it.
"""

import importlib.metadata
import logging
import shutil
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copeca.analysis.status import INFRASTRUCTURE, TRUNCATED, classify
from copeca.config.models import AdversarialThresholds, EditGroundTruth, Mode, Scenario, Task
from copeca.orchestration.state import provision_arm
from copeca.orchestration.validation import (
    check_tool_availability,
    detect_multi_version_installs,
    resolve_cli_version,
    resolve_tool_version,
    scan_worktree_for_ambient_files,
)
from copeca.runners.base import BaseRunner
from copeca.runners.cost import compute_cost
from copeca.tasks.mutations import apply_mutations
from copeca.tasks.validator import GRADER_VERSION, check_correctness

logger = logging.getLogger(__name__)


# ── Run-abort flag ────────────────────────────────────────────────────────────
#
# Set by the CLI's SIGINT/SIGTERM handler so an interrupted run stops dispatching
# new work items (already-running agents are killed separately via the subprocess
# process-group registry). run_matrix clears it at the start of every run.
_abort_event = threading.Event()


def request_abort() -> None:
    """Signal run_matrix to stop starting new work items (RUN-E interrupt)."""
    _abort_event.set()


def abort_requested() -> bool:
    """True if an abort has been requested for the current run."""
    return _abort_event.is_set()


def clear_abort() -> None:
    """Reset the abort flag (called at the start of every run_matrix)."""
    _abort_event.clear()


def run_single(
    task: Task,
    mode_name: str,
    model: str,
    runner: BaseRunner,
    repo_mgr: Any,
    repo_uri: str | None = None,
    repo_commit: str | None = None,
    pricing: dict[str, float] | None = None,
    artifacts: bool = False,
    timeout_seconds: int = 300,
    mode: Mode | None = None,
    worktree_id: str | None = None,
    budget_usd: float | None = None,
    adversarial_thresholds: AdversarialThresholds | None = None,
    keep_worktree: bool = False,
    system_prompt: str | None = None,
) -> dict[str, Any]:
    """Execute a single copeca run — the complete measurement pipeline.

    Args:
        task: The task to run.
        mode_name: Mode identifier (baseline, experimental tool).
        model: Full model ID from runner pricing keys.
        runner: The BaseRunner instance (subprocess, future HTTP, etc.).
        repo_mgr: Repo manager providing worktree operations.
        repo_uri: Git clone URL (only needed on first clone for this repo).
        repo_commit: Git ref to pin the worktree at (None = HEAD).
        pricing: Per-million-token pricing dict with keys input, cache_creation,
                 cache_read, output. When provided, total_cost_usd is computed from
                 tokens * rates; the parser's cost is stored as vendor_cost_usd.
                 When None, total_cost_usd falls back to the parser's cost.
        artifacts: Whether to produce a .copeca zip.
        timeout_seconds: Wall-clock timeout for this run's subprocess.
        mode: The Mode model for this arm. When provided, provision_arm applies
              env overrides and config-dir isolation. None = clean baseline.
        worktree_id: Per-work-item discriminator forwarded to repo_mgr so
              concurrent workers for the same repo get distinct worktree paths.
              None lets repo_mgr generate a UUID (safe but non-deterministic).
        budget_usd: Dollar cap for this run; sourced from scenario.budget_usd.
              When provided, passed to build_command for runner enforcement and
              used to compute budget_exhausted.  None = no cap.
        adversarial_thresholds: Per-scenario flag thresholds. When None, the
              AdversarialThresholds defaults apply.

    Returns:
        The JSONL record as a dict. The caller is responsible for persisting it.
    """
    # 1. Verify toolchain
    repo_mgr.verify_toolchain(task.repo)

    # 1.5. Tool-availability preflight — fail BEFORE spending if a declared tool
    #      (MCP server command, wrapper, or the runner CLI) isn't installed.
    #      Otherwise the agent runs tool-less and the A/B silently reports a
    #      false null (shakedown SD-I).
    _tool_errors = check_tool_availability(mode, runner_cli=getattr(runner, "cli", None))
    if _tool_errors:
        raise RuntimeError("tool availability preflight failed: " + "; ".join(_tool_errors))

    # 2. Create worktree at the pinned commit. A task may pin its OWN commit
    #    (task.commit), overriding the repos.yaml default — so one repo can serve
    #    tasks authored against different code states (SD-O). Scoped to this work
    #    item so concurrent workers for the same repo never share a path.
    repo_commit = task.commit or repo_commit
    worktree = repo_mgr.create_worktree(
        task.repo, commit=repo_commit, uri=repo_uri, worktree_id=worktree_id
    )

    # harness is initialised to None so the finally block can check whether
    # provision_arm was called and a private_home was created.
    harness = None
    try:
        # 2.5. Workdir ambient-file scan — refuse if the cloned repo contains
        #      ambient instruction files that would contaminate the agent (Lock 2a,
        #      §13.3). Inside the try so the finally removes the clone on refusal;
        #      skip when isolation is absent or ambient_files=[].
        _ambient_names = getattr(getattr(runner, "isolation", None), "ambient_files", None) or []
        if _ambient_names:
            _contaminated = scan_worktree_for_ambient_files(Path(worktree), _ambient_names)
            if _contaminated:
                raise RuntimeError(
                    f"CONTAMINATED_WORKDIR: worktree contains ambient instruction file(s) "
                    f"{_contaminated} that would contaminate the agent; remove them from "
                    f"the repo/clone or exclude this task. (Lock 2a, architecture §13.3)"
                )

        # 3. Run setup
        repo_mgr.setup(worktree)

        # 3.5. Provision arm harness — every arm (baseline AND experimental)
        # gets a private throwaway HOME + the isolation env vars so no host
        # CLI config leaks in or out (architecture §13.2).
        _isolation = getattr(runner, "isolation", None)
        harness = provision_arm(
            mode,
            worktree=Path(worktree),
            arm_name=mode_name,
            isolation=_isolation,
        )

        # 4. Build committed mutation history (debug tasks only) — must run
        #    BEFORE working-tree mutations so the agent sees real git history.
        if task.mutation_sequence:
            repo_mgr.build_mutation_history(Path(worktree), task.mutation_sequence)

        # 4.5. Apply working-tree mutations (edit tasks) — uncommitted, after history.
        if task.mutations:
            apply_mutations(task.mutations, base_path=Path(worktree))

        # 5. Build command (apply wrapper prefix if harness declares one) and run.
        _append_sys_prompt = mode.append_system_prompt if mode is not None else None
        # Scenario-level system prompt (held constant across arms). "{cwd}" → the
        # per-run worktree so the agent is told its working directory, matching
        # reference harnesses that pass --system-prompt. None ⇒ the CLI's default.
        _system_prompt = system_prompt.replace("{cwd}", str(worktree)) if system_prompt else None
        command = runner.build_command(
            model=model,
            prompt=task.prompt,
            budget=budget_usd,
            tools=mode.tools if mode is not None else None,
            append_system_prompt=_append_sys_prompt,
            system_prompt=_system_prompt,
            mcp_config=harness.mcp_config_path,
            isolation=_isolation,
        )
        if harness.wrapper:
            command = list(harness.wrapper) + command
        # Build run env: start from harness.env (HOME + isolation vars + mode.env),
        # then inject the per-arm config dir if the runner declares a config_dir_env
        # name (runner-config-driven, not hardcoded).
        run_env = dict(harness.env)
        if harness.config_dir and getattr(runner, "config_dir_env", None):
            run_env[runner.config_dir_env] = str(harness.config_dir)
        parsed = runner.run(
            command,
            cwd=str(worktree),
            env=run_env,
            exclude=harness.exclude_keys if harness.exclude_keys else None,
        )

        # 5.5. Run test_command for edit tasks (P0 bug fix)
        test_command_passed: bool | None = None
        test_command_record: dict[str, Any] | None = None
        if isinstance(task.ground_truth, EditGroundTruth) and task.ground_truth.test_command:
            try:
                tc_result = subprocess.run(
                    task.ground_truth.test_command,
                    cwd=str(worktree),
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                test_command_passed = tc_result.returncode == 0
                test_command_record = {
                    "command": task.ground_truth.test_command,
                    "passed": test_command_passed,
                    "stdout": tc_result.stdout[:2000] if tc_result.stdout else "",
                    "stderr": tc_result.stderr[:2000] if tc_result.stderr else "",
                }
            except subprocess.TimeoutExpired:
                test_command_passed = False
                test_command_record = {
                    "command": task.ground_truth.test_command,
                    "passed": False,
                    "stdout": "",
                    "stderr": "test command timed out",
                }
            except Exception:
                test_command_passed = False
                test_command_record = {
                    "command": task.ground_truth.test_command,
                    "passed": False,
                    "stdout": "",
                    "stderr": "test command execution failed",
                }
        correct, detail = check_correctness(
            task.ground_truth,
            parsed.result_text,
            test_command_passed=test_command_passed,
        )

        # 6.5. Compute cost from tokens * pricing (when pricing is provided)
        _divergence: float | None = None
        _divergence_warning: str | None = None
        if pricing is not None:
            computed_cost = compute_cost(
                tokens={
                    "input_tokens": parsed.total_input_tokens,
                    "output_tokens": parsed.total_output_tokens,
                    "cache_creation_tokens": parsed.total_cache_creation_tokens,
                    "cache_read_tokens": parsed.total_cache_read_tokens,
                },
                pricing=pricing,
            )
            vendor_cost_usd = parsed.total_cost_usd
            # The provider's reported cost is the AUTHORITATIVE bill: it accounts
            # for cache hits, cache TTL (1h vs 5m), service tier and discounts,
            # none of which can be reconstructed from token counts. Use it as the
            # headline cost when present; keep the modeled (token-derived) cost as
            # a labeled cross-check / drift detector and as the fallback when a
            # runner reports no cost of its own (shakedown SD-D).
            if vendor_cost_usd is not None and vendor_cost_usd > 0:
                total_cost_usd = vendor_cost_usd
                cost_source = "vendor"
                divergence = abs(computed_cost - vendor_cost_usd) / vendor_cost_usd
                if divergence > 0.05:
                    _divergence = divergence
                    _divergence_warning = (
                        f"Modeled cost ({computed_cost:.4f}) is a token-derived "
                        f"estimate; it differs from the billed vendor cost "
                        f"({vendor_cost_usd:.4f}) by {divergence * 100:.1f}%. Token "
                        f"counts cannot capture cache TTL / tier / discounts — the "
                        f"billed cost is authoritative."
                    )
            else:
                total_cost_usd = computed_cost
                cost_source = "modeled"
        else:
            total_cost_usd = parsed.total_cost_usd
            vendor_cost_usd = None
            computed_cost = None
            cost_source = "vendor"
        # 6.6 Compute adversarial flags — must run after grading so correct/
        #     result_text are available.
        _thresholds = adversarial_thresholds or AdversarialThresholds()
        flags = _compute_adversarial_flags(
            parsed=parsed,
            total_cost_usd=total_cost_usd,
            budget_usd=budget_usd,
            timeout_seconds=timeout_seconds,
            correct=correct,
            thresholds=_thresholds,
        )

        # 6.7 Tool-adoption: did a mode that declares an MCP tool actually invoke
        #     it? A declared-but-unused tool means the A/B may be a false null —
        #     record the flag so it is never silently treated as a clean result
        #     (shakedown SD-I). None for modes that declare no MCP tool.
        tool_adopted: bool | None = None
        _mcp = (mode.mcp_config or {}) if mode is not None else {}
        _servers = _mcp.get("mcpServers", {}) if isinstance(_mcp, dict) else {}
        if _servers:
            _names = [tc.name for tc in parsed.tool_calls]
            tool_adopted = any(n.startswith(f"mcp__{srv}__") for n in _names for srv in _servers)

        # 6.8 ISO-8: Version provenance — resolve tool + CLI versions at the I/O edge.
        #     Best-effort: failures log a warning and record None; never crash the run.
        #
        #     tool_version / tool_path: the first MCP server command in this mode's
        #     mcp_config (the tool under test). None for baseline / no mcp_config.
        #
        #     tool_under_test: declared identity list — ["mcp__<srv>__", ...] for each
        #     server in mcp_config.  Used by the trace gate so it can flag a contaminated
        #     baseline even when the experimental arm never called the tool (ISO-8 Part 4).
        #
        #     cli_version: runner CLI version from isolation.version_cmd. None when absent.
        tool_version: str | None = None
        tool_path: str | None = None
        tool_under_test: list[str] | None = None
        if _servers:
            # Resolve version from the first declared MCP server command
            _first_cmd = next(
                (
                    spec.get("command")
                    for spec in _servers.values()
                    if isinstance(spec, dict) and spec.get("command")
                ),
                None,
            )
            if _first_cmd:
                tool_version, tool_path = resolve_tool_version(_first_cmd)
                # Multi-version preflight: warn when multiple copies are installed
                _binary_name = Path(_first_cmd).name
                detect_multi_version_installs(
                    configured_command=_first_cmd,
                    binary_name=_binary_name,
                )
            # Declared identity: ["mcp__<srv>__", ...] for every server
            tool_under_test = [f"mcp__{srv}__" for srv in _servers]

        cli_version = resolve_cli_version(_isolation)

        # 7. Build JSONL record
        record: dict[str, Any] = {
            "task": task.name,
            "repo": task.repo,
            "category": task.category.value,
            "control": task.control,
            "language": task.language.value,
            "difficulty": task.difficulty.value,
            "mode": mode_name,
            "mode_append_system_prompt": _append_sys_prompt,
            "model": model,
            "runner": runner.name,
            "repetition": 0,
            "timestamp": datetime.now(UTC).isoformat(),
            "correct": correct,
            "correctness_detail": {
                "required_strings_passed": detail.required_strings_passed,
                "all_of_passed": detail.all_of_passed,
                "forbidden_strings_passed": detail.forbidden_strings_passed,
                "test_command_passed": detail.test_command_passed,
            },
            "num_turns": parsed.num_turns,
            "num_tool_calls": parsed.num_tool_calls,
            "tool_adopted": tool_adopted,
            "tool_version": tool_version,
            "tool_path": tool_path,
            "tool_under_test": tool_under_test,
            "cli_version": cli_version,
            "total_cost_usd": total_cost_usd,
            "cost_source": cost_source,
            "duration_ms": parsed.duration_ms,
            "context_tokens": (parsed.total_input_tokens + parsed.total_cache_creation_tokens),
            "output_tokens": parsed.total_output_tokens,
            "input_tokens": parsed.total_input_tokens,
            "cache_creation_tokens": parsed.total_cache_creation_tokens,
            "cache_read_tokens": parsed.total_cache_read_tokens,
            # Whole, as it was graded: a cut answer cannot be graded again from the record.
            "result_text": parsed.result_text or "",
            "tool_sequence": [tc.name for tc in parsed.tool_calls],
            "status": classify(
                error=parsed.error,
                reported_by_agent=parsed.error_reported_by_agent,
                cut_off=parsed.cut_off,
                # An edit task's answer is the changed code, whatever the agent said.
                answered=bool(parsed.result_text) or isinstance(task.ground_truth, EditGroundTruth),
            ),
            "error": parsed.error,
            "exit_code": parsed.exit_code,
            "adversarial_flags": flags,
            "test_command_output": test_command_record,
            "metadata": {
                "copeca_version": importlib.metadata.version("copeca"),
                "task_version": task.version,
                "grader_version": GRADER_VERSION,
            },
        }

        if vendor_cost_usd is not None:
            record["vendor_cost_usd"] = vendor_cost_usd
        if computed_cost is not None:
            record["computed_cost_usd"] = computed_cost

        if _divergence is not None:
            record["metadata"]["vendor_cost_divergence"] = _divergence
            record["metadata"]["vendor_cost_divergence_warning"] = _divergence_warning

        return record

    finally:
        # 9. Remove the clone — unless the caller asked to keep it for
        #    debugging, in which case the per-arm mcp.json / config dir / agent
        #    edits survive for inspection (shakedown SD-C).
        if keep_worktree:
            logger.info("Keeping clone for inspection: %s", worktree)
        else:
            repo_mgr.remove_worktree(worktree)

        # 9.5. Remove the per-arm private HOME — zero host footprint
        # (architecture §13.2). Always removed regardless of keep_worktree so
        # no temp dirs accumulate across repeated runs.
        if harness is not None and harness.private_home is not None:
            _private_home = Path(harness.private_home)
            if _private_home.exists():
                shutil.rmtree(_private_home, ignore_errors=True)


def _compute_adversarial_flags(
    parsed: Any,
    total_cost_usd: float,
    budget_usd: float | None,
    timeout_seconds: int,
    correct: bool | None,
    thresholds: AdversarialThresholds,
) -> dict[str, bool | None]:
    """Compute adversarial flags from parsed run data (plan §5).

    Flags that cannot be computed from available data are None (not False).
    All thresholds come from the caller-supplied AdversarialThresholds.
    """
    # talkative_failure: verbose output AND wrong answer.
    # null when correctness is unknown (correct=None) — data genuinely missing.
    if correct is None:
        talkative_failure: bool | None = None
    else:
        output_tokens = parsed.total_output_tokens
        talkative_failure = output_tokens > thresholds.talkative_tokens and not correct

    # tool_storm: excessive tool calls.
    # null only if num_tool_calls is unavailable; the RunResult always has it,
    # so this will always be bool in practice.
    num_calls = parsed.num_tool_calls
    tool_storm: bool | None = num_calls > thresholds.tool_storm_calls

    # budget_exhausted: cost >= cap AND no result produced.
    if budget_usd is None:
        budget_exhausted: bool | None = None
    else:
        result_empty = not parsed.result_text  # covers "" and None
        budget_exhausted = total_cost_usd >= budget_usd and result_empty

    return {
        "timeout": (parsed.duration_ms >= timeout_seconds * 1000 if timeout_seconds > 0 else None),
        "budget_exhausted": budget_exhausted,
        "error": parsed.error is not None,
        "token_snowball": _check_token_snowball(parsed, thresholds.snowball_factor),
        "talkative_failure": talkative_failure,
        "tool_storm": tool_storm,
    }


def _check_token_snowball(parsed: Any, factor: float = 2.0) -> bool | None:
    """Check if any turn's output grows past num_turns × avg(first_3) × factor.

    Plan §5 formula: max(per_turn) > num_turns × avg(first_3_turns) × factor
    Returns None when data is genuinely missing (< 3 turns or zero avg).
    """
    if parsed.num_turns < 3 or not parsed.turns:
        return None
    first_three = parsed.turns[:3]
    avg_first = sum(t.output_tokens for t in first_three) / len(first_three)
    if avg_first == 0:
        return None
    threshold = parsed.num_turns * avg_first * factor
    max_output = max(t.output_tokens for t in parsed.turns)
    return max_output > threshold


def run_matrix(
    scenario: Scenario,
    tasks: list[Task],
    modes: list[str],
    runner_factory: Any,
    repo_mgr: Any,
    repos: dict[str, Any] | None = None,
    on_record: Callable[[dict[str, Any]], None] | None = None,
    max_workers: int = 1,
    pricing: dict[str, dict[str, float]] | None = None,
    mode_defs: dict[str, Mode] | None = None,
    keep_worktrees: bool = False,
) -> list[dict[str, Any]]:
    """Run a scenario matrix: tasks x modes x reps x models concurrently.

    Builds the full cartesian product work list, then dispatches each
    work item to a ThreadPoolExecutor. Each worker creates its own runner
    and worktree, coarsening external processes while I/O waits.

    Args:
        scenario: The scenario defining the matrix shape.
        tasks: Pre-loaded Task instances matching scenario.tasks.
        modes: List of mode names to run for each task.
        runner_factory: Callable(mode, model) -> BaseRunner.
        repo_mgr: Repo manager providing worktree operations.
        repos: Dict mapping repo keys to Repo models (for URIs and commits).
        on_record: Optional sink invoked with each record AS it completes (success or
                   error). Persistence is injected here so I/O stays at the edge —
                   run_matrix itself never writes to disk (architecture.md §7.8).
        max_workers: Maximum concurrent workers (default 1 = sequential).
        mode_defs: Dict mapping mode names to Mode models. Each work item's
                   mode_obj is resolved from here so provision_arm applies the
                   mode's env/wrapper/setup. When None (or a name is absent),
                   that arm runs the clean baseline harness.

    Returns:
        List of JSONL record dicts, one per run.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Fresh run: clear any abort left set by a prior interrupted run in this process.
    clear_abort()

    task_lookup = {t.name: t for t in tasks}
    repos_dict = repos or {}

    # Build the full work list: (task, mode, model, rep, repo_uri, repo_commit)
    work_items: list[dict[str, Any]] = []
    for task_name in scenario.tasks:
        task = task_lookup.get(task_name)
        if task is None:
            logger.warning("Skipping task '%s' — not found in loaded tasks", task_name)
            continue

        repo_info = repos_dict.get(task.repo)
        repo_uri = repo_info.url if repo_info else None
        repo_commit = repo_info.commit if repo_info else None

        for mode_name in modes:
            for rep in range(scenario.repetitions):
                for model in scenario.models:
                    work_items.append(
                        {
                            "task": task,
                            "task_name": task_name,
                            "mode_name": mode_name,
                            "model": model,
                            "rep": rep,
                            "repo_uri": repo_uri,
                            "repo_commit": repo_commit,
                            "mode_obj": (mode_defs or {}).get(mode_name),
                        }
                    )

    logger.info(
        "Matrix: %d work items, max_workers=%d",
        len(work_items),
        max_workers,
    )

    records: list[dict[str, Any]] = []

    if not work_items:
        return records

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_item = {
            executor.submit(
                _run_one_work_item,
                item,
                runner_factory,
                repo_mgr,
                scenario,
                pricing,
                keep_worktrees,
            ): item
            for item in work_items
        }

        for future in as_completed(future_to_item):
            item = future_to_item[future]
            try:
                record = future.result()
            except Exception as exc:
                logger.error(
                    "Run failed: task=%s mode=%s model=%s rep=%d: %s",
                    item["task_name"],
                    item["mode_name"],
                    item["model"],
                    item["rep"],
                    exc,
                )
                record = {
                    "task": item["task"].name,
                    "repo": item["task"].repo,
                    "mode": item["mode_name"],
                    "model": item["model"],
                    "runner": "unknown",
                    "repetition": item["rep"],
                    "timestamp": datetime.now(UTC).isoformat(),
                    "correct": False,
                    "status": TRUNCATED
                    if isinstance(exc, subprocess.TimeoutExpired)
                    else INFRASTRUCTURE,
                    "error": str(exc),
                }
            # Every record names the size of the plan, so a file that lost runs says so.
            record.setdefault("metadata", {})["planned_runs"] = scenario.planned_runs
            # Persist as we go (sink injected by the caller — I/O at the edge), so a crash
            # mid-matrix keeps completed records instead of losing the whole batch.
            records.append(record)
            if on_record is not None:
                on_record(record)

            # AUTH-3: fail-fast on auth / credential errors so the operator isn't
            # billed for a full scenario of doomed runs.  Check after persisting so
            # the first error record is kept (useful for diagnosis).
            _record_error = record.get("error") or ""
            if _record_error and _is_auth_error(_record_error):
                request_abort()  # again, for an error that was raised and never became a record
                raise RuntimeError(
                    f"CLI not authenticated — run `claude login` or set a scoped API key "
                    f"(architecture §13.2); aborting scenario so you don't spend on "
                    f"{len(work_items) - len(records)} doomed run(s). "
                    f"Auth error: {_record_error}"
                )

    return records


# Auth-error signatures that warrant an immediate scenario abort.  Case-insensitive.
_AUTH_ERROR_PATTERNS = (
    "not logged in",
    "please run /login",
    "credit balance",
    "authentication",
    "not authenticated",
)


def _is_auth_error(error_text: str) -> bool:
    """Return True when error_text matches a known auth / credential failure signature."""
    lower = error_text.lower()
    return any(pat in lower for pat in _AUTH_ERROR_PATTERNS)


def _run_one_work_item(
    item: dict[str, Any],
    runner_factory: Any,
    repo_mgr: Any,
    scenario: Scenario,
    pricing: dict[str, dict[str, float]] | None,
    keep_worktrees: bool = False,
) -> dict[str, Any]:
    """Execute a single work item in a thread worker.

    Creates its own runner instance and delegates to run_single.
    This is the callable submitted to the thread pool.
    """
    # Interrupt fast: if the run was aborted (CLI signal handler), don't start a
    # new agent — surface it as an aborted record instead (RUN-E).
    if abort_requested():
        raise RuntimeError("run interrupted — work item skipped before start")

    runner = runner_factory(item["mode_name"], item["model"])
    model_pricing: dict[str, float] | None = None
    if pricing is not None:
        model_pricing = pricing.get(item["model"])

    logger.info(
        "Running: task=%s mode=%s model=%s rep=%d",
        item["task_name"],
        item["mode_name"],
        item["model"],
        item["rep"],
    )

    mode_obj: Mode | None = item.get("mode_obj")
    # Derive a stable, human-readable discriminator from the work-item tuple.
    # This is embedded in the worktree directory name so concurrent workers
    # for the same repo always land on distinct filesystem paths.
    task_key = item["task_name"].replace("/", "_")
    mode_key = item["mode_name"].replace("/", "_")
    model_key = item["model"].replace("/", "_")
    worktree_id = f"{task_key}__{mode_key}__{model_key}__rep{item['rep']}"
    record = run_single(
        task=item["task"],
        mode_name=item["mode_name"],
        model=item["model"],
        runner=runner,
        repo_mgr=repo_mgr,
        repo_uri=item["repo_uri"],
        repo_commit=item["repo_commit"],
        pricing=model_pricing,
        timeout_seconds=scenario.timeout_seconds,
        mode=mode_obj,
        worktree_id=worktree_id,
        budget_usd=scenario.budget_usd,
        adversarial_thresholds=scenario.adversarial_thresholds,
        keep_worktree=keep_worktrees,
        system_prompt=scenario.system_prompt,
    )
    record["repetition"] = item["rep"]
    # Stop here, in the worker: it takes its next item the moment this returns, before
    # the thread that reads the results could raise the flag, and that run is paid for.
    if _is_auth_error(record.get("error") or ""):
        request_abort()
    return record
