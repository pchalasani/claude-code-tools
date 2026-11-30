"""Listings, lookups and the search index see a paginated Codex session once.

Issue #274: a long Codex session is a base rollout plus segment files
(``rollout-<ts>-<SESSION>_<SEGMENT>.jsonl``). Every listing names the
base file once, parses the session id (never the segment id) from any
of its files, and reads content and recency from the whole chain.
Real tmp Codex homes; no mocks.
"""

import json
import os
import sqlite3
from pathlib import Path

import pytest

from claude_code_tools.amux.activity import _ROLLOUT
from claude_code_tools.find_codex_session import (
    extract_session_id_from_filename,
    find_sessions,
)
from claude_code_tools.issue_reply_delivery import _codex_home_for_thread
from claude_code_tools.resolve_session import enumerate_codex_sessions, resolve
from claude_code_tools.session_resolution import resolve_session_query
from claude_code_tools.session_utils import (
    _iter_named_session_files,
    find_session_file,
)
from tests.test_codex_history_chain import (  # noqa: F401
    SEG1,
    SEG2,
    SESSION,
    _msg,
    _rollout,
    _write,
    chain,
)

SEG3 = "01a1f1fc-9a41-7b50-b1c0-bd9d85360299"


def _age(chain: dict) -> None:
    """Give base < seg1 < seg2 distinct, increasing mtimes."""
    for offset, key in enumerate(("base", "seg1", "seg2")):
        stamp = 1_700_000_000 + offset * 1000
        os.utime(chain[key], (stamp, stamp))


# ---------------------------------------------------------------- parsing


def test_extract_session_id_from_segment_filename() -> None:
    """A segment filename yields the session id, a base name is unchanged."""
    seg = f"rollout-2026-11-14T16-38-20-{SESSION}_{SEG1}.jsonl"
    base = f"rollout-2026-11-07T07-58-09-{SESSION}.jsonl"
    assert extract_session_id_from_filename(seg) == SESSION
    assert extract_session_id_from_filename(base) == SESSION
    # Non-UUID ids keep the old "everything after the timestamp" rule.
    odd = "rollout-2025-01-01T00-00-00-not-a-uuid.jsonl"
    assert extract_session_id_from_filename(odd) == "not-a-uuid"


def test_amux_rollout_regex_names_the_session() -> None:
    """amux maps the open live segment to its session id."""
    seg = f"rollout-2026-11-14T16-38-20-{SESSION}_{SEG1}.jsonl"
    base = f"rollout-2026-11-07T07-58-09-{SESSION}.jsonl"
    seg_match = _ROLLOUT.fullmatch(seg)
    base_match = _ROLLOUT.fullmatch(base)
    assert seg_match is not None and seg_match.group(1) == SESSION
    assert base_match is not None and base_match.group(1) == SESSION


# ---------------------------------------------------------------- find_sessions


def test_find_sessions_lists_chain_once(chain: dict) -> None:
    """The session appears once, as its base, with whole-chain content."""
    with open(chain["seg2"], "ab") as f:
        f.write(_msg("assistant", "SEG2 closing reply that is long enough"))
    _age(chain)
    matches = find_sessions(chain["home"], [], num_matches=None,
                            global_search=True)
    assert len(matches) == 1
    match = matches[0]
    assert match["session_id"] == SESSION
    assert match["file_path"] == str(chain["base"])
    # 2 kept base messages + 2 + 3; the abandoned base turn is excluded.
    assert match["lines"] == 7
    assert "SEG2 closing reply" in match["preview"]
    assert match["mod_time"] == chain["seg2"].stat().st_mtime


def test_find_sessions_keywords_search_whole_chain(chain: dict) -> None:
    """Keywords match segment text, never text past the base offset."""
    hits = find_sessions(chain["home"], ["SEG2 final"], global_search=True)
    assert [m["session_id"] for m in hits] == [SESSION]
    assert find_sessions(chain["home"], ["ABANDONED"], global_search=True) == []


def test_find_sessions_orders_by_newest_segment(chain: dict) -> None:
    """A long session active today sorts above a newer-based idle one."""
    home = chain["home"]
    other = "01a1aaaa-0000-7000-8000-000000000002"
    path = _rollout(home, "2026/11/10", "10-00-00", other)
    _write(
        path,
        (json.dumps({"type": "session_meta", "payload": {
            "id": other, "cwd": str(chain["tmp"]), "timestamp":
            "2026-11-10T10:00:00.000Z"}}) + "\n").encode(),
        _msg("user", "an unrelated other session question"),
    )
    _age(chain)
    os.utime(path, (1_600_000_000, 1_600_000_000))
    matches = find_sessions(home, [], num_matches=None, global_search=True)
    assert [m["session_id"] for m in matches] == [SESSION, other]


def test_find_sessions_broken_chain_warns(
    chain: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken chain is reported, not listed with partial content."""
    chain["seg1"].unlink()
    assert find_sessions(chain["home"], [], global_search=True) == []
    assert "incomplete" in capsys.readouterr().err


# ---------------------------------------------------------------- resolver


def test_disk_fallback_enumerates_base_dated_by_newest(chain: dict) -> None:
    """Without a database: one record, the base file, newest mtime."""
    _age(chain)
    records = enumerate_codex_sessions(chain["home"].resolve())
    assert [r.session_id for r in records] == [SESSION]
    assert records[0].session_file == str(chain["base"].resolve())
    assert records[0]._modified_timestamp == chain["seg2"].stat().st_mtime


def _state_db(home: Path, rollout: Path) -> None:
    """Write a minimal Codex state DB whose row names ``rollout``."""
    connection = sqlite3.connect(home / "state_5.sqlite")
    connection.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, "
        "cwd TEXT, title TEXT, archived INTEGER)"
    )
    connection.execute(
        "INSERT INTO threads VALUES (?, ?, ?, ?, 0)",
        (SESSION, str(rollout), "/tmp/proj", "long session"),
    )
    connection.commit()
    connection.close()


def test_database_row_naming_segment_resolves_to_base(chain: dict) -> None:
    """Codex's row names the newest segment; the record names the base."""
    _age(chain)
    home = chain["home"].resolve()
    _state_db(home, chain["seg2"])
    records = enumerate_codex_sessions(home)
    assert len(records) == 1
    record = records[0]
    assert record.session_id == SESSION
    assert record.name == "long session"
    assert record.session_file == str(chain["base"].resolve())
    assert record._modified_timestamp == chain["seg2"].stat().st_mtime
    result = resolve(SESSION, "codex", home)
    assert result.kind == "single"
    assert result.records[0].session_file == str(chain["base"].resolve())


# ---------------------------------------------------------------- id lookups


def test_named_lookups_skip_segments(chain: dict) -> None:
    """Id lookups find only the base file, so they are not ambiguous."""
    claude = chain["tmp"] / ".claude"
    claude.mkdir()
    home = str(chain["home"])
    named = list(_iter_named_session_files(SESSION, str(claude), home))
    assert named == [("codex", chain["base"])]
    found = find_session_file(SESSION, str(claude), home)
    assert found is not None and found[1] == chain["base"]
    resolved = resolve_session_query(
        SESSION, agent="codex", claude_home=str(claude), codex_home=home
    )
    assert resolved.session_file.resolve() == chain["base"].resolve()


def test_issue_reply_home_found_for_paginated_thread(chain: dict) -> None:
    """The account directory holding the base file owns the thread."""
    home = chain["home"]
    assert _codex_home_for_thread(SESSION, home) == home.resolve()


# ---------------------------------------------------------------- search index


def _index(tmp: Path):
    """Open a fresh tantivy session index under ``tmp``."""
    pytest.importorskip("tantivy")
    from claude_code_tools.search_index import SessionIndex

    return SessionIndex(tmp / "index")


def _files(home: Path) -> list[Path]:
    """List rollout files exactly as build_index globs them."""
    return sorted((home / "sessions").glob("????/??/??/*.jsonl"))


def _ids(index, query: str) -> list[str]:
    """Return the session ids a search returns."""
    return [r["session_id"] for r in index.search(query)]


def test_index_one_document_over_whole_chain(chain: dict) -> None:
    """One document per session, searchable across every segment."""
    index = _index(chain["tmp"])
    stats = index.index_from_jsonl(_files(chain["home"]),
                                   codex_home=chain["home"])
    assert stats["indexed"] == 1
    assert _ids(index, "SEG2") == [SESSION]
    assert _ids(index, "BASE") == [SESSION]
    assert _ids(index, "ABANDONED") == []
    result = index.search("SEG1")[0]
    assert result["export_path"] == str(chain["base"])


def test_index_refreshes_when_segment_grows_or_appears(chain: dict) -> None:
    """A grown newest segment or a brand-new segment re-indexes the base."""
    home = chain["home"]
    index = _index(chain["tmp"])
    index.index_from_jsonl(_files(home), codex_home=home)
    assert index.index_from_jsonl(_files(home), codex_home=home)[
        "indexed"
    ] == 0

    with open(chain["seg2"], "ab") as f:
        f.write(_msg("user", "grown zebracorn question",
                     "2026-11-30T03:00:00.000Z"))
    assert index.index_from_jsonl(_files(home), codex_home=home)[
        "indexed"
    ] == 1
    assert _ids(index, "zebracorn") == [SESSION]

    from tests.test_codex_history_chain import _meta

    seg2_size = chain["seg2"].stat().st_size
    seg3 = _rollout(home, "2026/11/30", "04-00-00", SESSION, SEG3)
    _write(
        seg3,
        _meta(str(chain["tmp"] / "proj"), (SEG2, seg2_size)),
        _msg("user", "brand new quokkafish segment",
             "2026-11-30T04:00:00.000Z"),
    )
    assert index.index_from_jsonl(_files(home), codex_home=home)[
        "indexed"
    ] == 1
    assert _ids(index, "quokkafish") == [SESSION]
    assert _ids(index, "zebracorn") == [SESSION]
