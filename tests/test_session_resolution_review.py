"""Regression tests for reviewed shared-session resolution edge cases."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from claude_code_tools.session_resolution import (
    ResolvedSessionQuery,
    SessionQueryError,
    resolve_session_query,
)
from tests.resolve_session_helpers import (
    FakeHome,
    _insert_codex_thread,
    _write_claude_session,
    _write_codex_session,
    claude_home,
    codex_home,
)

__all__ = ["claude_home", "codex_home"]


def _resolve(
    query: str,
    claude: FakeHome,
    codex: FakeHome,
    *,
    agent: str | None = None,
) -> ResolvedSessionQuery:
    """Resolve a query against isolated test homes."""
    return resolve_session_query(
        query,
        agent=agent,
        claude_home=str(claude.path),
        codex_home=str(codex.path),
    )


def test_long_hex_exact_name_outranks_id_fragment(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """An 8+ character exact name outranks another session's partial ID."""
    query = "deadbeef"
    named = _write_claude_session(
        claude_home.path,
        "eeee4444-4444-4444-8444-444444444444",
        claude_home.directories[0],
        query,
        1_720_000_000.0,
    )
    _write_claude_session(
        claude_home.path,
        f"ffff{query}-beef-4444-8444-444444444444",
        claude_home.directories[1],
        "Different session",
        1_720_000_001.0,
    )

    result = _resolve(
        query, claude_home, codex_home, agent="claude"
    )

    assert result.session_file == named.resolve()


def test_cross_agent_exact_name_outranks_id_substring(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """Global tier ordering favors an exact name across agent homes."""
    query = "deadbeef"
    named = _write_claude_session(
        claude_home.path,
        "eeee4444-4444-4444-8444-444444444444",
        claude_home.directories[0],
        query,
        1_720_000_000.0,
    )
    _write_codex_session(
        codex_home.path,
        f"eeee{query}-4444-4444-8444-444444444444",
        codex_home.directories[1],
        1_720_000_001.0,
    )

    result = _resolve(query, claude_home, codex_home)

    assert result.agent == "claude"
    assert result.session_file == named.resolve()


def test_direct_path_rejects_superficial_codex_marker(
    tmp_path: Path,
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """Content detection alone cannot make malformed Codex JSONL resumable."""
    malformed = tmp_path / "not-session.jsonl"
    malformed.write_text(
        '{"type":"response_item","payload":null}\n',
        encoding="utf-8",
    )

    with pytest.raises(SessionQueryError, match="Could not detect agent"):
        _resolve(str(malformed), claude_home, codex_home)


def test_direct_path_preserves_content_detected_claude_behavior(
    tmp_path: Path,
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """Direct-path validation does not change content-detected Claude files."""
    session_file = tmp_path / "content-detected-claude.jsonl"
    session_file.write_text(
        '{"type":"custom-title","sessionId":"superficial"}\n',
        encoding="utf-8",
    )

    result = _resolve(str(session_file), claude_home, codex_home)

    assert result.agent == "claude"
    assert result.session_file == session_file.absolute()


def test_full_id_fast_path_checks_codex_database_collision(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """A database-only duplicate full ID remains ambiguous."""
    session_id = "11111111-1111-4111-8111-111111111111"
    _write_claude_session(
        claude_home.path,
        session_id,
        claude_home.directories[0],
        "Claude duplicate",
        1_720_000_100.0,
    )
    rollout = _write_codex_session(
        codex_home.path,
        session_id,
        codex_home.directories[0],
        1_720_000_101.0,
    )
    archived = codex_home.path / "archived_sessions" / rollout.name
    archived.parent.mkdir()
    rollout.rename(archived)
    _insert_codex_thread(
        codex_home.path / "state_5.sqlite",
        session_id,
        archived,
        codex_home.directories[0],
        "Codex duplicate",
        1_720_000_101,
        archived=True,
    )

    with pytest.raises(SessionQueryError, match="Ambiguous session") as error:
        _resolve(session_id, claude_home, codex_home)

    assert "[claude]" in str(error.value)
    assert "[codex]" in str(error.value)


def test_full_id_discards_ambiguous_filename_with_mismatched_content(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """Content-ID validation precedes resolver ambiguity classification."""
    session_id = "11111111-1111-4111-8111-111111111111"
    expected = _write_claude_session(
        claude_home.path,
        session_id,
        claude_home.directories[0],
        "Expected session",
        1_720_000_100.0,
    )
    misleading = (
        claude_home.path
        / "projects"
        / "z-bad"
        / f"{session_id}.jsonl"
    )
    misleading.parent.mkdir()
    misleading.write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "22222222-2222-4222-8222-222222222222",
                "cwd": claude_home.directories[1],
                "message": {"role": "user", "content": "misleading"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = _resolve(
        session_id, claude_home, codex_home, agent="claude"
    )

    assert result.session_file == expected.resolve()


def test_truncated_mismatched_records_preserve_ambiguity(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """Unvalidated records beyond the resolver cap prevent false not-found."""
    session_id = "11111111-1111-4111-8111-111111111111"
    for index in range(26):
        session_file = (
            claude_home.path
            / "projects"
            / f"duplicate-{index:02d}"
            / f"{session_id}.jsonl"
        )
        session_file.parent.mkdir()
        session_file.write_text(
            json.dumps(
                {
                    "type": "user",
                    "sessionId": (
                        session_id
                        if index == 0
                        else "22222222-2222-4222-8222-222222222222"
                    ),
                    "cwd": claude_home.directories[0],
                    "message": {"role": "user", "content": str(index)},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        session_file.touch()

    with pytest.raises(SessionQueryError, match="Ambiguous session"):
        _resolve(session_id, claude_home, codex_home, agent="claude")


def test_id_lookup_preserves_discovered_symlink(
    tmp_path: Path,
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """ID resolution retains an in-home symlink rather than its referent."""
    external = tmp_path / "external-session.jsonl"
    external.write_bytes(claude_home.files[2].read_bytes())
    discovered = claude_home.files[2]
    discovered.unlink()
    discovered.symlink_to(external)

    result = _resolve(
        claude_home.ids[2],
        claude_home,
        codex_home,
        agent="claude",
    )

    assert result.session_file == discovered.absolute()
    assert result.session_file.is_symlink()
    assert result.session_file.resolve() == external.resolve()


def test_constrained_invalid_home_surfaces_resolver_error(
    tmp_path: Path,
) -> None:
    """A missing constrained home is not mislabeled as a missing session."""
    missing = tmp_path / "missing-claude-home"

    with pytest.raises(SessionQueryError, match="Home does not exist"):
        resolve_session_query(
            "deadbeef",
            agent="claude",
            claude_home=str(missing),
        )


def test_failed_other_agent_is_suppressed_when_match_exists(
    tmp_path: Path,
    codex_home: FakeHome,
) -> None:
    """A usable result wins over another agent home's operational failure."""
    missing = tmp_path / "missing-claude-home"

    result = resolve_session_query(
        codex_home.ids[2],
        claude_home=str(missing),
        codex_home=str(codex_home.path),
    )

    assert result.agent == "codex"
    assert result.session_file == codex_home.files[2].resolve()


def test_stray_codex_state_file_cannot_bypass_exact_name(
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """A nonnumeric state filename does not defeat exact-name precedence."""
    query = "deadbeef"
    database = codex_home.path / "state_5.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE threads SET title = ? WHERE id = ?",
            (query, codex_home.ids[0]),
        )
        connection.commit()
    fragment = _write_codex_session(
        codex_home.path,
        f"eeee{query}-4444-4444-8444-444444444444",
        codex_home.directories[1],
        1_720_000_000.0,
    )
    (codex_home.path / "state_backup.sqlite").touch()

    result = _resolve(
        query, claude_home, codex_home, agent="codex"
    )

    assert fragment != codex_home.files[0]
    assert result.session_file == codex_home.files[0].resolve()


def test_database_id_prefix_outranks_active_mid_id_fragment(
    tmp_path: Path,
    claude_home: FakeHome,
    codex_home: FakeHome,
) -> None:
    """A database-only ID prefix forces full tiered resolution."""
    query = "deadbeef"
    archived_id = "deadbeef-1111-4111-8111-111111111111"
    active_id = "ffff1111-beef-4111-8111-1111deadbeef"
    archived_source = _write_codex_session(
        codex_home.path,
        archived_id,
        str(tmp_path / "archived"),
        1_720_000_000.0,
    )
    archived = codex_home.path / "archived_sessions" / archived_source.name
    archived.parent.mkdir()
    archived_source.rename(archived)
    active = _write_codex_session(
        codex_home.path,
        active_id,
        str(tmp_path / "active"),
        1_720_000_001.0,
    )
    _insert_codex_thread(
        codex_home.path / "state_5.sqlite",
        archived_id,
        archived,
        str(tmp_path / "archived"),
        "Archived exact prefix",
        1_720_000_000,
        archived=True,
    )

    result = _resolve(
        query, claude_home, codex_home, agent="codex"
    )

    assert query in active.name
    assert result.session_file == archived.resolve()


@pytest.mark.parametrize(
    "scenario", ["selected", "wrong-header", "wrong-owner", "symlink", "copied-home"]
)
def test_port_by_title_validates_paginated_rollout_identity(
    tmp_path: Path, codex_home: FakeHome, scenario: str,
) -> None:
    """A single-ID leaf's header must confirm the thread named in the index."""
    from click.testing import CliRunner

    from claude_code_tools.aichat import main
    from tests.test_port_session import _msg, _resp, _session_meta, write_rollout_lines

    title = "Review the selected transcript"
    thread_id = "7214147a-55e6-452f-9370-1154d8e1aac1"
    rollout_id = "12b3ba25-eda9-4c55-bdc0-ad17e98d2637"
    header_id, file_id = thread_id, rollout_id
    if scenario == "wrong-header":
        header_id, file_id = rollout_id, thread_id
    elif scenario == "wrong-owner":
        # The row and header claim this segment of another indexed thread.
        file_id = f"{codex_home.ids[0]}_{rollout_id}"
    if scenario == "symlink":
        relocated = tmp_path / "relocated"
        sessions = codex_home.path / "sessions"
        sessions.rename(relocated)
        sessions.symlink_to(relocated, target_is_directory=True)
    files_home = tmp_path / "original" if scenario == "copied-home" else codex_home.path
    meta = json.loads(_session_meta(0, header_id, str(tmp_path)))
    meta["payload"]["history_mode"] = "paginated"
    text = "Question in the selected rollout"
    leaf = write_rollout_lines(
        files_home, file_id, [json.dumps(meta), _resp(1, _msg("user", text))]
    )
    _insert_codex_thread(
        codex_home.path / "state_5.sqlite", thread_id, leaf, str(tmp_path), title, 1
    )
    destination = tmp_path / "claude"
    destination.mkdir()
    result = CliRunner().invoke(
        main,
        ["port", title, "--codex-home", str(codex_home.path),
         "--claude-home", str(destination)],
    )
    if scenario not in ("selected", "symlink"):
        assert result.exit_code == 1
        assert "Session not found" in result.output
        assert not list(destination.rglob("*.jsonl"))
        return
    assert result.exit_code == 0, result.output
    output, = destination.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == text
    # Mutating commands share the default resolver, which must never hand them
    # a lone immutable rollout for a stable thread.
    with pytest.raises(SessionQueryError, match="Session not found"):
        resolve_session_query(
            title, agent="codex", claude_home=str(destination),
            codex_home=str(codex_home.path),
        )


@pytest.mark.parametrize("dual_id", [True, False])
def test_port_matches_base_filename_after_leaf_selection(
    tmp_path: Path, codex_home: FakeHome, dual_id: bool,
) -> None:
    """Both base lookup forms port the same selected branch, including after revert."""
    from click.testing import CliRunner

    from claude_code_tools.aichat import main
    from tests.test_port_session import _msg, _resp, _session_meta, write_rollout_lines

    stable = "7214147a-55e6-452f-9370-1154d8e1aac1"
    rollout = "12b3ba25-eda9-4c55-bdc0-ad17e98d2637"
    meta = json.loads(_session_meta(0, stable, str(tmp_path)))
    meta["payload"]["history_mode"] = "paginated"
    base = _write_codex_session(
        codex_home.path, stable, str(tmp_path), 1_720_000_000.0,
        [meta, json.loads(_resp(1, _msg("user", "unselected base")))],
    )
    base = base.rename(base.with_name(base.name.replace("10-00-00", "09-46-36")))
    title = "Decided branch"
    text = "Question on the selected branch"
    leaf = write_rollout_lines(
        codex_home.path, f"{stable}_{rollout}" if dual_id else rollout,
        [json.dumps(meta), _resp(1, _msg("user", text))],
    )
    _insert_codex_thread(
        codex_home.path / "state_5.sqlite", stable, leaf, str(tmp_path), title, 1
    )
    for index, query in enumerate((base.name, "2026-07-14T09-46", title, leaf.name)):
        destination = tmp_path / f"output-{index}"
        destination.mkdir()
        result = CliRunner().invoke(
            main, ["port", query, "--codex-home", str(codex_home.path),
                   "--claude-home", str(destination)],
        )
        assert result.exit_code == 0, result.output
        output, = destination.rglob("*.jsonl")
        first = json.loads(output.read_text().splitlines()[0])
        assert first["message"]["content"][0]["text"] == text


@pytest.mark.parametrize(
    "physical_name",
    ["descriptive", "parent", "bare-parent", "grandparent", "unrelated"],
)
def test_renamed_fork_validates_its_discovered_filename(
    tmp_path: Path, physical_name: str
) -> None:
    """A renamed copy with only session_id can still prove its identity."""
    from claude_code_tools.session_resolution import _validated_fast_candidates

    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    grandparent = "cccc3333-3333-4333-8333-333333333333"
    child_parent = (
        "dddd4444-4444-4444-8444-444444444444"
        if physical_name == "unrelated" else parent
    )
    codex = tmp_path / "codex"
    link = _write_codex_session(
        codex, child, str(tmp_path), 1_720_000_000.0,
        [
            {"type": "session_meta", "payload": {
                "session_id": child, "forked_from_id": child_parent,
                "cwd": str(tmp_path),
            }},
            {"type": "session_meta", "payload": {
                "id": parent, "forked_from_id": grandparent,
            }},
            {"type": "session_meta", "payload": {"id": grandparent}},
        ],
    )
    names = {
        "descriptive": "review.jsonl",
        "parent": f"rollout-2026-11-30T01-02-03-{parent}.jsonl",
        "bare-parent": f"{parent}.jsonl",
        "grandparent": f"rollout-2026-11-30T01-02-03-{grandparent}.jsonl",
        "unrelated": f"rollout-2026-11-30T01-02-03-{grandparent}.jsonl",
    }
    target = link.rename(tmp_path / names[physical_name])
    link.symlink_to(target)
    matches = _validated_fast_candidates(
        child, "codex", str(tmp_path / "claude"), str(codex)
    )
    if physical_name == "unrelated":
        assert matches == []
        return
    assert matches is not None
    match, = matches
    assert match.resolved.session_file == link
    assert match.session_id == child
    resolved = resolve_session_query(
        child, agent="codex", claude_home=str(tmp_path / "claude"),
        codex_home=str(codex),
    )
    assert resolved.session_file == link


def test_finder_reads_owner_with_late_invalid_utf8(tmp_path: Path) -> None:
    """A damaged later record leaves readable owner metadata available."""
    from claude_code_tools.find_codex_session import extract_session_metadata

    owner = "aaaa1111-1111-4111-8111-111111111111"
    path = tmp_path / "review.jsonl"
    line = json.dumps({"type": "session_meta", "payload": {"id": owner}})
    path.write_bytes(line.encode() + b"\n" + b"{}\n" * 5000 + b"\xff\n")
    metadata = extract_session_metadata(path)
    assert metadata and metadata["id"] == owner


def test_in_place_repair_uses_the_existing_rollout_filename(tmp_path: Path) -> None:
    """The repair script can promote an owner stored after an unrelated header."""
    from scripts.fix_session_metadata import scan_directory

    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    path = tmp_path / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    ancestor = {"type": "session_meta", "payload": {"id": parent, "cwd": "/parent"}}
    owner = {"type": "session_meta", "payload": {"id": child, "cwd": "/child"}}
    path.write_text(f"{json.dumps(ancestor)}\n{json.dumps(owner)}\n")
    stats = scan_directory(tmp_path, "codex", dry_run=False)
    assert stats == {"total": 1, "mismatched": 1, "fixed": 1, "errors": 0}
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert records == [owner, ancestor]


@pytest.mark.parametrize("keywords", [[], ["searchable"], ["damaged-only"]])
def test_find_sessions_scans_past_invalid_utf8(
    tmp_path: Path, keywords: list[str]
) -> None:
    """A damaged rollout row does not hide or match neighboring valid turns."""
    from claude_code_tools.find_codex_session import find_sessions

    owner = "aaaa1111-1111-4111-8111-111111111111"
    home = tmp_path / "codex"
    path = _write_codex_session(home, owner, str(tmp_path), 1_720_000_000.0)
    path = path.rename(path.with_name("rollout-review.jsonl"))
    text = "A searchable user message after the damaged row."
    turn = {
        "type": "response_item",
        "payload": {"role": "user", "content": [{"text": text}]},
    }
    with path.open("ab") as transcript:
        transcript.write(b"{}\n" * 5000 + b'{"damaged-only":"\xff"}\n')
        transcript.write((json.dumps(turn) + "\n").encode())
    hits = find_sessions(home, keywords, global_search=True)
    if keywords == ["damaged-only"]:
        assert hits == []
    else:
        match, = hits
        assert match["session_id"] == owner
        assert match["lines"] == 1
        assert match["preview"] == f"[user] {text}"


@pytest.mark.parametrize("key", ["id", "session_id"])
@pytest.mark.parametrize("connected", [True, False])
def test_grandparent_named_rollout_displays_its_leaf(
    tmp_path: Path, key: str, connected: bool
) -> None:
    """Only the selected header's own ancestors can disprove its filename."""
    from claude_code_tools.export_session import extract_session_metadata
    from claude_code_tools.find_codex_session import find_sessions

    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    grandparent = "cccc3333-3333-4333-8333-333333333333"
    home = tmp_path / "codex"
    rows = [
        {key: child, "cwd": "/child"},
        {"id": grandparent, "cwd": "/grandparent"},
        {"id": parent, "forked_from_id": grandparent, "cwd": "/parent"},
    ]
    if connected:
        rows[0]["forked_from_id"] = parent
    path = _write_codex_session(
        home, grandparent, "/grandparent", 1_720_000_000.0,
        [{"type": "session_meta", "payload": row} for row in rows],
    )
    found, = find_sessions(home, [], global_search=True)
    exported = extract_session_metadata(path, "codex")
    assert found["cwd"] == exported["cwd"] == "/child"
    assert found["session_id"] == (child if connected else grandparent)
    historical_id = grandparent if key == "id" else path.stem
    assert exported["session_id"] == (child if connected else historical_id)


@pytest.mark.parametrize("mode", ["original_only", "no_trim", "all"])
def test_finder_derivation_filters_ignore_later_invalid_utf8(
    tmp_path: Path, mode: str
) -> None:
    """A damaged body cannot erase a valid trim marker in the first record."""
    from claude_code_tools.find_codex_session import find_sessions

    home = tmp_path / "codex"
    original = "aaaa1111-1111-4111-8111-111111111111"
    trimmed = "bbbb2222-2222-4222-8222-222222222222"
    for owner in (original, trimmed):
        row = {"type": "session_meta", "payload": {"id": owner}}
        if owner == trimmed:
            row["trim_metadata"] = {}
        path = _write_codex_session(home, owner, str(tmp_path), 1_720_000_000.0, [row])
        with path.open("ab") as stream:
            stream.write(b"{}\n" * 500 + b"\xff\n")

    hits = find_sessions(
        home, [], global_search=True,
        original_only=mode == "original_only", no_trim=mode == "no_trim",
    )
    expected = {original: False, trimmed: True} if mode == "all" else {original: False}
    assert {hit["session_id"]: hit["is_trimmed"] for hit in hits} == expected
