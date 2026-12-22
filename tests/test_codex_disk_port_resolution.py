"""Port a single-ID revert through its stable thread ID without a usable index."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_code_tools.aichat import main
from tests.test_port_session import _msg, _resp, _session_meta, write_rollout_lines


@pytest.mark.parametrize("archived", [False, True], ids=["active", "archive"])
@pytest.mark.parametrize("damaged_index", [False, True], ids=["missing", "damaged"])
def test_port_stable_id_after_single_id_revert(
    tmp_path: Path, damaged_index: bool, archived: bool
) -> None:
    """A lone revert's filename carries the rollout ID and its header the thread ID."""
    codex_home = tmp_path / "codex"
    claude_home = tmp_path / "claude"
    claude_home.mkdir()
    stable_id = "7214147a-55e6-452f-9370-1154d8e1aac1"
    rollout_id = "12b3ba25-eda9-4c55-bdc0-ad17e98d2637"
    meta = json.loads(_session_meta(0, stable_id, str(tmp_path)))
    meta["payload"]["history_mode"] = "paginated"
    text = "First question after reverting the thread"
    leaf = write_rollout_lines(
        codex_home, rollout_id, [json.dumps(meta), _resp(1, _msg("user", text))]
    )
    if archived:
        archive = codex_home / "archived_sessions"
        archive.mkdir()
        leaf.rename(archive / leaf.name)
        shutil.rmtree(codex_home / "sessions")
    if damaged_index:
        (codex_home / "state_5.sqlite").write_bytes(b"damaged SQLite database")

    result = CliRunner().invoke(
        main,
        ["port", stable_id, "--codex-home", str(codex_home),
         "--claude-home", str(claude_home)],
    )

    assert result.exit_code == 0, result.output
    output, = claude_home.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == text


@pytest.mark.parametrize("symlink", [False, True], ids=["base-filename", "linked-home"])
def test_port_unindexed_chain_across_days(tmp_path: Path, symlink: bool) -> None:
    """A base alias or a linked sessions tree still locates the complete chain."""
    from tests.test_codex_history_chain import (
        SEG1, SEG2, SESSION, _meta, _msg as message, _rollout, _write,
    )

    home = tmp_path / "codex"
    destination = tmp_path / "claude"
    destination.mkdir()
    parent_id = SEG1 if symlink else SESSION
    parent = _rollout(home, "2026/11/07", "07-58-09", parent_id)
    offset = _write(parent, _meta(str(tmp_path), None), message("user", "before"))
    leaf = _rollout(home, "2026/11/08", "11-00-00", SEG2)
    _write(leaf, _meta(str(tmp_path), (parent_id, offset)), message("user", "after"))
    if symlink:
        sessions = home / "sessions"
        target = sessions.rename(tmp_path / "relocated")
        sessions.symlink_to(target, target_is_directory=True)

    result = CliRunner().invoke(
        main,
        ["port", SESSION if symlink else parent.name, "--codex-home", str(home),
         "--claude-home", str(destination)],
    )

    assert result.exit_code == 0, result.output
    output, = destination.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == "before\n\nafter"


def test_port_id_prefix_beats_another_threads_filename(tmp_path: Path) -> None:
    """Disk-only stable-ID prefixes outrank a substring in another thread's ID."""
    home = tmp_path / "codex"
    dest = tmp_path / "claude"
    dest.mkdir()
    for thread, rollout, text in [
        ("abcd147a-55e6-452f-9370-1154d8e1aac1",
         "12b3ba25-eda9-4c55-bdc0-ad17e98d2637", "prefix"),
        ("90abcd7a-55e6-452f-9370-1154d8e1aac1",
         "90abcd7a-55e6-452f-9370-1154d8e1aac1", "substring"),
    ]:
        meta = json.loads(_session_meta(0, thread, str(tmp_path)))
        meta["payload"]["history_mode"] = "paginated"
        write_rollout_lines(
            home, rollout, [json.dumps(meta), _resp(1, _msg("user", text))]
        )

    result = CliRunner().invoke(
        main, ["port", "abcd", "--codex-home", str(home), "--claude-home", str(dest)]
    )

    assert result.exit_code == 0, result.output
    output, = dest.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == "prefix"


@pytest.mark.parametrize("indexed", [False, True], ids=["disk-filename", "index-title"])
def test_port_plain_base_in_linked_tree_uses_writer(
    tmp_path: Path, indexed: bool
) -> None:
    """The writer's branch wins even when the looked-up base lacks history markers."""
    from tests.resolve_session_helpers import (
        _create_threads_database, _insert_codex_thread,
    )
    from tests.test_codex_history_chain import SEG1, SESSION

    fcntl = pytest.importorskip("fcntl")
    if not shutil.which("lsof"):
        pytest.skip("writer descriptor inspection requires lsof")
    home = tmp_path / "codex"
    home.mkdir()
    storage = tmp_path / "relocated"
    storage.mkdir()
    (home / "sessions").symlink_to(storage, target_is_directory=True)
    destination = tmp_path / "claude"
    destination.mkdir()
    header = _session_meta(0, SESSION, str(tmp_path))
    base = write_rollout_lines(
        home, SESSION, [header, _resp(1, _msg("user", "stale base"))]
    )
    paginated = json.loads(header)
    paginated["payload"]["history_mode"] = "paginated"
    leaf = write_rollout_lines(
        home, f"{SESSION}_{SEG1}",
        [json.dumps(paginated), _resp(2, _msg("user", "writer branch"))],
    )
    query = base.name
    if indexed:
        database = home / "state_5.sqlite"
        _create_threads_database(database)
        query = "Indexed thread title"
        _insert_codex_thread(database, SESSION, base, str(tmp_path), query, 1)
    lock = home / "thread-writer-locks" / f"{SESSION}.lock"
    lock.parent.mkdir()
    with lock.open("w+") as handle, leaf.open("a"):
        fcntl.flock(handle, fcntl.LOCK_EX)
        result = CliRunner().invoke(
            main,
            ["port", query, "--codex-home", str(home),
             "--claude-home", str(destination)],
        )

    assert result.exit_code == 0, result.output
    output, = destination.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == "writer branch"


@pytest.mark.parametrize("query_kind", ["id", "title", "base-filename"])
@pytest.mark.parametrize("base_newer", [False, True], ids=["revert-newer", "base-newer"])
def test_plain_base_and_single_id_revert_without_sqlite(
    tmp_path: Path, base_newer: bool, query_kind: str
) -> None:
    """Every lookup for the same thread exports the revert, independent of mtimes."""
    import os

    from tests.test_codex_history_chain import SEG1, SESSION

    home = tmp_path / "codex"
    dest = tmp_path / "claude"
    dest.mkdir()
    header = _session_meta(0, SESSION, str(tmp_path))
    base = write_rollout_lines(
        home, SESSION, [header, _resp(1, _msg("user", "discarded transcript"))]
    )
    revert = json.loads(header)
    revert["payload"]["history_mode"] = "paginated"
    leaf = write_rollout_lines(
        home, SEG1, [json.dumps(revert), _resp(2, _msg("user", "selected transcript"))]
    )
    os.utime(base, (200, 200) if base_newer else (100, 100))
    os.utime(leaf, (150, 150))
    title = "Post-revert thread"
    (home / "session_index.jsonl").write_text(
        json.dumps({"id": SESSION, "thread_name": title}) + "\n"
    )
    query = {"id": SESSION, "title": title, "base-filename": base.name}[query_kind]

    result = CliRunner().invoke(
        main, ["port", query, "--codex-home", str(home), "--claude-home", str(dest)]
    )

    assert result.exit_code == 0, result.output
    output, = dest.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == "selected transcript"
