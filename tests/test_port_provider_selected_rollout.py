"""Provider ports of a paginated thread follow its selected history."""

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_code_tools.aichat import main
from tests.test_codex_history_chain import (
    SESSION,
    SelectedBranch,
    _texts,
    selected_branch,
)

__all__ = ["selected_branch"]


@pytest.mark.parametrize("query", [SESSION, "Selected branch"])
def test_provider_port_uses_selected_rollout(
    selected_branch: SelectedBranch, tmp_path: Path, query: str
) -> None:
    """An ID and a SQLite title both copy the selected single-ID revert."""
    home = selected_branch.home
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("ALTER TABLE threads ADD COLUMN title TEXT")
        db.execute("UPDATE threads SET title = ?", ("Selected branch",))
    claude_home = tmp_path / "claude"
    claude_home.mkdir()
    before = set(home.rglob("rollout-*.jsonl"))
    result = CliRunner().invoke(
        main,
        [
            "port", query, "--provider", "local-test",
            "--codex-home", str(home), "--claude-home", str(claude_home),
        ],
    )
    assert result.exit_code == 0, result.output
    output, = set(home.rglob("rollout-*.jsonl")) - before
    lines = output.read_text(encoding="utf-8").splitlines()
    assert _texts(lines) == [
        "earlier λ diagnosis", "middle answer", "selected question", "selected answer",
    ]
    parent = json.loads(lines[0])["continue_metadata"]["parent_session_file"]
    assert Path(parent) == selected_branch.leaf
