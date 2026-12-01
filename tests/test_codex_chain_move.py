"""Move, delete and provider-retarget of paginated Codex sessions (#274).

Reuses the real tmp chain fixture (base + 2 segments, abandoned line
past the base's offset) from ``tests/test_codex_history_chain.py``.
No mocks.
"""

import json
import shutil
from pathlib import Path

import pytest

from claude_code_tools.codex_history_chain import (
    CodexHistoryChainError,
    codex_thread_files,
    resolve_codex_history,
)
from claude_code_tools.delete_session import (
    delete_resolved_session,
    get_session_info,
    session_files_to_delete,
)
from claude_code_tools.move_account import (
    _direct_account_match,
    find_codex_sessions_in_home,
    move_codex_session_between_homes,
)
from claude_code_tools.port_codex_provider import retarget_codex_session
from tests.test_codex_history_chain import (  # noqa: F401
    SEG1,
    SEG2,
    SESSION,
    _meta,
    _msg,
    _rollout,
    _texts,
    _write,
    chain,
)

FULL = [
    "BASE question one",
    "BASE answer one",
    "SEG1 question two",
    "SEG1 answer two",
    "SEG2 final question",
    "SEG2 final answer",
]


def _target(chain: dict) -> Path:
    """Create an empty target Codex home."""
    dst = chain["tmp"] / ".codex-other"
    (dst / "sessions").mkdir(parents=True)
    return dst


def test_listing_names_only_the_base(chain: dict) -> None:
    """Segments are links of one session, not sessions of their own."""
    got = find_codex_sessions_in_home(chain["home"], SESSION)
    assert [c.path for c in got] == [chain["base"]]
    assert got[0].session_id == SESSION


def test_direct_segment_path_maps_to_base(chain: dict) -> None:
    """Pointing move-account at a segment file selects the session."""
    match = _direct_account_match(str(chain["seg2"]), [chain["home"]], "codex")
    assert match is not None
    assert match.candidate.path == chain["base"]


def test_move_carries_every_file_and_resumes(chain: dict) -> None:
    """All links move with their relative paths; the chain resolves."""
    src, dst = chain["home"], _target(chain)
    rels = [f.relative_to(src) for f in codex_thread_files(chain["base"])]
    result = move_codex_session_between_homes(chain["base"], src, dst)

    assert result.files_moved == 3
    assert result.session_id == SESSION
    assert result.dest_file == (dst / chain["base"].relative_to(src)).resolve()
    for rel in rels:
        assert (dst / rel).is_file()
        assert not (src / rel).exists()
    history = resolve_codex_history(result.dest_file)
    assert history.newest_path.name == chain["seg2"].name
    assert _texts(history.iter_text_lines()) == FULL
    # The moved session is found in the target by its id, once.
    found = find_codex_sessions_in_home(dst, SESSION)
    assert [c.path for c in found] == [dst / rels[0]]


def test_move_keeps_archived_segment_location(chain: dict) -> None:
    """A link in archived_sessions moves to archived_sessions."""
    src, dst = chain["home"], _target(chain)
    archived = src / "archived_sessions" / chain["seg1"].name
    archived.parent.mkdir()
    shutil.move(chain["seg1"], archived)
    result = move_codex_session_between_homes(chain["base"], src, dst)
    assert result.files_moved == 3
    assert (dst / "archived_sessions" / archived.name).is_file()
    assert not archived.exists()
    assert _texts(resolve_codex_history(result.dest_file).iter_text_lines()) == (
        FULL
    )


def test_move_keep_copies_every_file(chain: dict) -> None:
    """--keep leaves every source link in place."""
    src, dst = chain["home"], _target(chain)
    result = move_codex_session_between_homes(chain["base"], src, dst, keep=True)
    assert result.files_moved == 3
    for key in ("base", "seg1", "seg2"):
        assert chain[key].is_file()


def test_move_rejects_segment_clash_in_target(chain: dict) -> None:
    """A target holding any link of the session is a clash; nothing moves."""
    src, dst = chain["home"], _target(chain)
    clash = dst / "sessions" / "2026" / "11" / "20" / chain["seg2"].name
    clash.parent.mkdir(parents=True)
    clash.write_text("{}\n")
    with pytest.raises(ValueError, match="already exists"):
        move_codex_session_between_homes(chain["base"], src, dst)
    assert all(chain[k].is_file() for k in ("base", "seg1", "seg2"))
    assert not (dst / chain["base"].relative_to(src)).exists()


def test_move_broken_chain_fails_before_copying(chain: dict) -> None:
    """A missing link surfaces CodexHistoryChainError; target untouched."""
    src, dst = chain["home"], _target(chain)
    chain["seg1"].unlink()
    with pytest.raises(CodexHistoryChainError, match=SEG1):
        move_codex_session_between_homes(chain["base"], src, dst)
    assert chain["base"].is_file() and chain["seg2"].is_file()
    assert not any(dst.rglob("rollout-*.jsonl"))


def test_move_unresolvable_target_chain_rolls_back(chain: dict) -> None:
    """A fork whose parent lies in another thread cannot move alone."""
    src, dst = chain["home"], _target(chain)
    fork_id = "01a1f000-0000-7000-8000-000000000002"
    fork = _rollout(src, "2026/11/20", "10-00-00", fork_id)
    _write(
        fork,
        _meta("/fork", (SEG2, chain["seg2"].stat().st_size), sid=fork_id),
        _msg("user", "FORK question"),
    )
    with pytest.raises(CodexHistoryChainError):
        move_codex_session_between_homes(fork, src, dst)
    assert fork.is_file()
    assert not any(dst.rglob("rollout-*.jsonl"))


def test_delete_removes_every_file(chain: dict) -> None:
    """Delete lists and removes the base and all segments."""
    files = session_files_to_delete(chain["base"])
    assert files[0] == chain["base"]
    assert set(files) == {chain["base"], chain["seg1"], chain["seg2"]}
    info = get_session_info(chain["base"])
    assert info["last_user_msg"] == "SEG2 final question"
    assert info["last_timestamp"] == "2026-11-30T02:27:15.000Z"
    delete_resolved_session(chain["base"], force=True)
    assert not any(chain["home"].rglob("rollout-*.jsonl"))


def test_delete_broken_chain_still_deletes_all(chain: dict, capsys) -> None:
    """A broken chain warns, then deletes every remaining file."""
    chain["seg1"].unlink()
    delete_resolved_session(chain["base"], force=True)
    assert "Warning" in capsys.readouterr().err
    assert not any(chain["home"].rglob("rollout-*.jsonl"))


def test_delete_non_paginated_is_one_file(tmp_path: Path) -> None:
    """A plain rollout deletes only itself, even with a same-id copy."""
    home = tmp_path / ".codex"
    plain = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    _write(plain, _line_meta(), _msg("user", "hi"))
    copy = home / "archived_sessions" / plain.name
    copy.parent.mkdir(parents=True)
    copy.write_bytes(plain.read_bytes())
    assert session_files_to_delete(plain) == [plain]
    delete_resolved_session(plain, force=True)
    assert not plain.exists() and copy.exists()


def _line_meta() -> bytes:
    """A non-paginated session_meta line."""
    record = {
        "timestamp": "2026-11-07T07:58:09.000Z",
        "type": "session_meta",
        "payload": {"id": SESSION, "cwd": "/p", "model_provider": "openai"},
    }
    return (json.dumps(record) + "\n").encode("utf-8")


def test_retarget_writes_single_full_rollout(chain: dict) -> None:
    """Retarget copies the whole chain into one non-paginated rollout."""
    new_id, out, _ = retarget_codex_session(chain["base"], "local-fractal")
    lines = out.read_text(encoding="utf-8").splitlines()
    metas = [json.loads(x) for x in lines if '"session_meta"' in x]
    assert len(metas) == 1
    payload = metas[0]["payload"]
    assert payload["id"] == new_id
    assert payload["forked_from_id"] == SESSION
    assert payload["model_provider"] == "local-fractal"
    assert "history_base" not in payload
    assert "history_mode" not in payload
    assert _texts(lines) == FULL
    assert "ABANDONED" not in out.read_text(encoding="utf-8")
    history = resolve_codex_history(out)
    assert not history.is_paginated


def test_retarget_broken_chain_writes_nothing(chain: dict) -> None:
    """A missing link fails loudly and leaves no new rollout."""
    chain["seg1"].unlink()
    before = set(chain["home"].rglob("rollout-*.jsonl"))
    with pytest.raises(CodexHistoryChainError, match=SEG1):
        retarget_codex_session(chain["base"], "local-fractal")
    assert set(chain["home"].rglob("rollout-*.jsonl")) == before
