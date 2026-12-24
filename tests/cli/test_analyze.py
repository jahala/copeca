"""Test `copeca analyze` CLI command end-to-end."""

import json
import subprocess


def copeca(*args):
    """Run copeca CLI via the installed entry point and return CompletedProcess."""
    return subprocess.run(
        ["copeca", *args],
        capture_output=True,
        text=True,
        timeout=10,
    )


class TestAnalyzeCli:
    def test_analyze_valid_jsonl_exits_zero(self, tmp_path):
        """copeca analyze on valid JSONL produces markdown, exits 0."""
        jl = tmp_path / "results.jsonl"
        jl.write_text('{"task":"a","correct":true,"total_cost_usd":0.05,"mode":"baseline"}\n')
        result = copeca("analyze", str(jl))
        assert result.returncode == 0
        assert "Cost Per Correct" in result.stdout

    def test_analyze_format_json(self, tmp_path):
        """--format json produces valid JSON with cost_per_correct."""
        jl = tmp_path / "results.jsonl"
        jl.write_text('{"task":"a","correct":true,"total_cost_usd":0.05,"mode":"baseline"}\n')
        result = copeca("analyze", str(jl), "--format", "json")
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert "cost_per_correct" in data
        assert data["num_records"] == 1

    def test_analyze_empty_jsonl_exits_one(self, tmp_path):
        """Empty file -> exit 1 with error message."""
        jl = tmp_path / "empty.jsonl"
        jl.write_text("")
        result = copeca("analyze", str(jl))
        assert result.returncode == 1

    def test_analyze_nonexistent_file_exits_two(self, tmp_path):
        """Missing file -> exit 2."""
        result = copeca("analyze", str(tmp_path / "nope.jsonl"))
        assert result.returncode == 2

    def test_analyze_output_flag_writes_file(self, tmp_path):
        """-o writes report to file."""
        jl = tmp_path / "results.jsonl"
        jl.write_text('{"task":"a","correct":true,"total_cost_usd":0.05,"mode":"baseline"}\n')
        out = tmp_path / "report.md"
        result = copeca("analyze", str(jl), "-o", str(out))
        assert result.returncode == 0
        assert out.exists()
        assert "Cost Per Correct" in out.read_text()

    def test_a_run_recorded_twice_is_refused_before_any_number(self, tmp_path):
        """Three records for three planned runs, but one run is there twice."""
        row = {"task": "a", "mode": "baseline", "model": "m", "correct": True}
        row |= {"total_cost_usd": 0.05, "metadata": {"planned_runs": 3}}
        jl = tmp_path / "results.jsonl"
        jl.write_text("".join(json.dumps(row | {"repetition": r}) + "\n" for r in (0, 1, 1)))
        for args in (("analyze", str(jl)), ("compare", str(jl), str(jl))):
            result = copeca(*args)
            assert result.returncode == 1
            assert result.stdout == ""
            assert "a  mode=baseline  model=m  rep01  (2 records)" in result.stderr

    def test_regrade_writes_a_new_file_that_can_be_analysed(self, tmp_path):
        """The task was corrected after the run: the stored answer is right after all."""
        tasks = tmp_path / "tasks"
        tasks.mkdir()
        (tasks / "a.yaml").write_text(
            "name: a\nsource: test\nrepo: r\ntype: comprehension\ncategory: locate\n"
            "language: rust\ndifficulty: easy\nversion: 2\nprompt: p\n"
            "ground_truth:\n  required_strings: [Matcher]\n"
        )
        row = {"task": "a", "mode": "baseline", "model": "m", "repetition": 0}
        row |= {"correct": False, "total_cost_usd": 0.05, "result_text": "Matcher"}
        jl, out = tmp_path / "results.jsonl", tmp_path / "regraded.jsonl"
        jl.write_text(json.dumps(row) + "\n")
        first = jl.read_bytes()

        args = ("regrade", str(jl), "--tasks", str(tasks), "-o", str(out))
        result = copeca(*args)

        assert result.returncode == 0, result.stderr
        assert "regraded 1/1 correct" in result.stdout
        assert jl.read_bytes() == first
        assert "1/1" in copeca("analyze", str(out)).stdout
        assert copeca(*args).returncode == 1  # never writes over a results file
