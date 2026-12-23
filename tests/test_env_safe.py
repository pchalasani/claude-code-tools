"""env-safe reports keys and never prints a value."""

import subprocess
import sys
from pathlib import Path

import pytest

SECRET = "hunter2-very-secret"


def run(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run env-safe on ``path``."""
    return subprocess.run(
        [sys.executable, "-m", "claude_code_tools.env_safe", "--file", str(path), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """A file with a plain, an exported, an empty and two malformed lines."""
    path = tmp_path / "config.txt"
    path.write_text(
        f"PLAIN={SECRET}\nexport EXPORTED={SECRET}\nEMPTY=\n"
        f"bad-key={SECRET}\n{SECRET}\n"
    )
    return path


@pytest.mark.parametrize(
    "args",
    [("list",), ("list", "--status"), ("check", "PLAIN"), ("count",), ("validate",)],
)
def test_no_command_prints_a_value(config: Path, args: tuple[str, ...]) -> None:
    """Malformed lines are reported by number only."""
    result = run(config, *args)
    assert SECRET not in result.stdout + result.stderr
    assert "ine 4" in result.stdout + result.stderr


def test_exported_variables_are_variables(config: Path) -> None:
    """``export KEY=value`` counts as a definition of KEY."""
    assert run(config, "list").stdout.split() == ["EMPTY", "EXPORTED", "PLAIN"]
    assert run(config, "check", "EXPORTED").returncode == 0


def test_the_last_assignment_of_a_key_wins(tmp_path: Path) -> None:
    """As when a shell or dotenv loads the file."""
    path = tmp_path / "config.txt"
    path.write_text("export KEY=\nKEY=value\n")
    assert run(path, "list").stdout.split() == ["KEY"]
    assert "defined with a value" in run(path, "check", "KEY").stdout
