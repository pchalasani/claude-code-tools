"""Port ownership checks for native paginated Codex rollouts."""

import json
from pathlib import Path

import pytest

from claude_code_tools.codex_history_chain import CodexHistoryChainError
from claude_code_tools.port_codex_to_claude import port_codex_session_to_claude
from tests.test_codex_history_chain import (
    FORK,
    SEG1,
    SEG2,
    SESSION,
    _line,
    _meta,
    _msg,
    _rollout,
    _select_leaf,
    _write,
)


@pytest.mark.parametrize("marked", [True, False], ids=["marked", "unmarked"])
def test_explicit_segment_rejects_contradictory_owner(
    tmp_path: Path, marked: bool
) -> None:
    """Passing a contradictory segment must not port the header owner's transcript."""
    home = tmp_path / "codex"
    entry = _rollout(home, "2026/11/16", "19-51-17", FORK, SEG1)
    header = json.loads(_meta("/repo", None))
    if not marked:
        header["payload"].pop("history_mode")
    _write(entry, _line(header))
    indexed = _rollout(home, "2026/11/16", "19-51-18", SESSION, SEG2)
    _write(indexed, _meta("/repo", None), _msg("user", "other thread"))
    _select_leaf(home, indexed)

    other = _rollout(home, "2026/11/17", "19-51-18", FORK)
    header["payload"].update(id=FORK, session_id=FORK, history_mode="paginated")
    _write(other, _line(header), _msg("user", "filename owner's thread"))

    target = tmp_path / "claude"
    with pytest.raises(CodexHistoryChainError, match="does not belong"):
        port_codex_session_to_claude(entry, target)
    assert not target.exists()


@pytest.mark.parametrize("indexed", [True, False], ids=["sqlite", "disk"])
def test_port_reads_session_id_on_revert(tmp_path: Path, indexed: bool) -> None:
    """A revert whose sole owner field is session_id can be ported by path."""
    home = tmp_path / "codex"
    leaf = _rollout(home, "2026/11/16", "19-51-17", SEG2)
    header = json.loads(_meta("/repo", None))
    if indexed:
        del header["payload"]["id"]
    else:
        header["payload"]["id"] = None
    _write(leaf, _line(header), _msg("user", "selected conversation"))
    if indexed:
        _select_leaf(home, leaf)

    _, output = port_codex_session_to_claude(leaf, tmp_path / "claude")
    assert "selected conversation" in output.read_text(encoding="utf-8")
