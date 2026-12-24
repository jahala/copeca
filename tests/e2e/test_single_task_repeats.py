"""Running one task again is its next repetition, not the same run counted twice."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

FAKE_AGENT = Path(__file__).parent / "fake_agent.py"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.mark.e2e
def test_the_same_task_run_twice_can_be_analysed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "main")
    (source / "matcher.rs").write_text("pub trait Matcher {}\n")
    _git(source, "add", "matcher.rs")
    who = ("-c", "user.name=copeca", "-c", "user.email=test@copeca.test")
    _git(source, *who, "commit", "-q", "-m", "initial")
    commit = _git(source, "rev-parse", "HEAD")

    bench = tmp_path / "bench"
    (bench / "tasks").mkdir(parents=True)
    (bench / "defaults" / "runners").mkdir(parents=True)
    (bench / "repos.yaml").write_text(
        f"local:\n  url: {source}\n  commit: {commit}\n  language: rust\n"
    )
    (bench / "defaults" / "runners" / "fake.yaml").write_text(
        f"runner:\n  cli: {sys.executable}\n  default_args: ['{FAKE_AGENT}']\n"
        "  arg_map: {prompt_separator: --}\n  parser: stream_json\n"
    )
    task = bench / "tasks" / "find.yaml"
    task.write_text(
        "name: find\nsource: test\nrepo: local\ntype: comprehension\ncategory: locate\n"
        "language: rust\ndifficulty: easy\nversion: 1\nprompt: Where is the Matcher trait?\n"
        "ground_truth:\n  required_strings: [Matcher trait]\n"
    )

    def copeca(*args: str) -> str:
        done = subprocess.run(
            ["copeca", *args], cwd=bench, capture_output=True, text=True, timeout=120
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    for _ in range(2):
        copeca("run", "--task", str(task), "--runner", "fake", "--model", "m")

    lines = (bench / "results" / "bench.jsonl").read_text().splitlines()
    assert [json.loads(line)["repetition"] for line in lines] == [0, 1]
    assert "2/2" in copeca("analyze", "results/bench.jsonl")
