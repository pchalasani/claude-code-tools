"""Port ownership checks for native paginated Codex rollouts."""

import json
from pathlib import Path

import pytest

from claude_code_tools import codex_live_rollout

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


@pytest.mark.parametrize(
    ("segment_id", "header_owner"),
    [(SEG1, SESSION), (FORK, SESSION), (SEG1, SESSION.replace("-", ""))],
    ids=["distinct", "repeated", "noncanonical-header"],
)
@pytest.mark.parametrize("marked", [True, False], ids=["marked", "unmarked"])
def test_explicit_segment_rejects_contradictory_owner(
    tmp_path: Path, marked: bool, segment_id: str, header_owner: str
) -> None:
    """Passing a contradictory segment must not port the header owner's transcript."""
    home = tmp_path / "codex"
    entry = _rollout(home, "2026/11/16", "19-51-17", FORK, segment_id)
    header = json.loads(_meta("/repo", None))
    header["payload"].update(id=header_owner, session_id=header_owner)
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


def _unmarked_base(home: Path) -> Path:
    """Write the original rollout of a thread that subsequently paginated."""
    base = _rollout(home, "2026/11/16", "19-51-16", SESSION)
    header = {"type": "session_meta", "payload": {"id": SESSION, "cwd": "/repo"}}
    _write(base, _line(header), _msg("user", "unmarked base"))
    return base


def test_unmarked_base_honors_active_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit base path must surface the platform's idle-thread requirement."""
    home = tmp_path / "codex"
    base = _unmarked_base(home)

    def active_writer(home_path: Path, thread_id: str) -> Path:
        assert (home_path, thread_id) == (home, SESSION)
        raise ValueError("close the Codex session, then port again")

    monkeypatch.setattr(codex_live_rollout, "live_rollout_path", active_writer)
    target = tmp_path / "claude"
    with pytest.raises(CodexHistoryChainError, match="close the Codex session"):
        port_codex_session_to_claude(base, target)
    assert not target.exists()


def test_writer_can_select_unmarked_base_over_indexed_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A port from an indexed leaf follows a live writer back to the old base."""
    home = tmp_path / "codex"
    base = _unmarked_base(home)
    leaf = _rollout(home, "2026/11/16", "19-51-17", SEG2)
    _write(leaf, _meta("/repo", None), _msg("user", "discarded leaf"))
    _select_leaf(home, leaf)

    def live_writer(home_path: Path, thread_id: str) -> Path:
        assert (home_path, thread_id) == (home, SESSION)
        return base

    monkeypatch.setattr(codex_live_rollout, "live_rollout_path", live_writer)
    _, output = port_codex_session_to_claude(leaf, tmp_path / "claude")
    transcript = output.read_text(encoding="utf-8")
    assert "unmarked base" in transcript
    assert "discarded leaf" not in transcript


@pytest.mark.parametrize("owner_field", ["id", "session_id"])
def test_port_resolves_metadata_only_revert_by_owner(
    tmp_path: Path, owner_field: str
) -> None:
    """Resolve an unindexed leaf and port the conversation inherited from its parent."""
    from claude_code_tools.port_service import port_codex_session, resolve_port_session

    home = tmp_path / "codex"
    parent = _rollout(home, "2026/11/16", "19-51-16", FORK)
    size = _write(parent, _meta("/repo", None, sid=FORK), _msg("user", "inherited"))
    leaf = _rollout(home, "2026/11/16", "19-51-17", SEG2)
    payload = {
        "id": None,
        owner_field: SESSION,
        "history_base": {"thread_id": FORK, "end_byte_offset": size},
    }
    header = {
        "timestamp": "2026-11-16T19:51:17Z",
        "type": "session_meta",
        "payload": payload,
    }
    _write(leaf, _line(header))

    dest = str(tmp_path / "claude")
    Path(dest).mkdir()
    resolved = resolve_port_session(SESSION, claude_home=dest, codex_home=str(home))
    assert Path(resolved.session_file) == leaf
    result = port_codex_session(resolved.session_file, claude_home=dest)
    assert "inherited" in result.output_file.read_text(encoding="utf-8")
