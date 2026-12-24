"""The version has one home, pyproject.toml, and the installed command reports it."""

import subprocess
import tomllib
from pathlib import Path

import copeca

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_the_command_and_the_package_report_the_version_in_pyproject():
    version = tomllib.loads(PYPROJECT.read_text())["project"]["version"]
    result = subprocess.run(["copeca", "--version"], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"copeca {version}\n"
    assert copeca.__version__ == version
