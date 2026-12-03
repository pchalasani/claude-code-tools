"""Provider ports of a paginated thread follow its selected history."""

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_code_tools.aichat import main
from tests.test_codex_history_chain import (
    SEG2,
    SESSION,
    SelectedBranch,
    _line,
    _meta,
    _msg,
    _rollout,
    _texts,
    _write,
    selected_branch,
)

__all__ = ["selected_branch"]


@pytest.mark.parametrize("query", [SESSION, "Selected branch"])
@pytest.mark.parametrize("marked_base", [True, False])
def test_provider_port_uses_selected_rollout(
    selected_branch: SelectedBranch, tmp_path: Path, query: str, marked_base: bool
) -> None:
    """An ID and a SQLite title both copy the selected single-ID revert."""
    home = selected_branch.home
    if not marked_base:
        # Preserve the byte offsets held by the descendants.
        marker = b', "history_mode": "paginated"'
        data = selected_branch.base.read_bytes()
        assert marker in data
        selected_branch.base.write_bytes(data.replace(marker, b" " * len(marker), 1))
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


def test_provider_port_records_session_id_only_parent(tmp_path: Path) -> None:
    """A selected root revert can name its source only through session_id."""
    from claude_code_tools.port_codex_provider import retarget_codex_session

    home = tmp_path / "codex"
    leaf = _rollout(home, "2026/11/16", "19-51-17", SEG2)
    header = json.loads(_meta("/repo", None))
    del header["payload"]["id"]
    _write(leaf, _line(header), _msg("user", "selected message"))
    _, output, _ = retarget_codex_session(leaf, "local-test", home)
    first = json.loads(output.read_text(encoding="utf-8").splitlines()[0])
    assert first["payload"]["forked_from_id"] == SESSION
    assert first["continue_metadata"]["parent_session_id"] == SESSION


@pytest.mark.parametrize("query", ["path", SESSION, "Selected branch"])
def test_provider_checks_writer_before_loading_posix_output_helpers(
    selected_branch: SelectedBranch, tmp_path: Path, query: str
) -> None:
    """The CLI can report a Windows lock conflict before opening any output."""
    import subprocess
    import sys

    with sqlite3.connect(selected_branch.home / "state_5.sqlite") as db:
        db.execute("ALTER TABLE threads ADD COLUMN title TEXT")
        db.execute("UPDATE threads SET title = ?", ("Selected branch",))
    if query == "path":
        query = str(selected_branch.base)
    lock_dir = selected_branch.home / "thread-writer-locks"
    lock_dir.mkdir()
    (lock_dir / f"{SESSION}.lock").touch()
    dest = tmp_path / "claude"
    dest.mkdir()
    before = set(selected_branch.home.rglob("*.jsonl"))
    # Exercise import order in a fresh process without a Unix locking module.
    driver = """
import sys
from types import SimpleNamespace
from claude_code_tools import codex_live_rollout
def locked(*args):
    raise PermissionError
sys.modules['fcntl'] = sys.modules['termios'] = sys.modules['tty'] = None
sys.modules['msvcrt'] = SimpleNamespace(locking=locked, LK_NBLCK=2)
codex_live_rollout.sys = SimpleNamespace(platform='win32')
from claude_code_tools.aichat import main
main()
"""
    result = subprocess.run(
        [sys.executable, "-c", driver, "port", query,
         "--provider", "local-test", "--codex-home", str(selected_branch.home),
         "--claude-home", str(dest)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert "close the Codex session, then port again" in result.stdout + result.stderr
    assert set(selected_branch.home.rglob("*.jsonl")) == before
