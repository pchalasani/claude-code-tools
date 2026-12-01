"""Recovery regressions for paginated Codex disk discovery."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from claude_code_tools import codex_rollout_history as history_module
from claude_code_tools.codex_rollout_history import (
    RolloutHistoryError,
    selected_rollout,
)
from claude_code_tools.resolve_session import (
    ResolverError,
    enumerate_codex_sessions,
    resolve,
)


@pytest.fixture
def paginated_thread(tmp_path: Path) -> tuple[Path, str, Path, Path]:
    home = tmp_path / "codex"
    sessions = home / "sessions" / "2026" / "11" / "30"
    sessions.mkdir(parents=True)
    stable = "00000001-0000-4000-8000-000000000000"
    leaf_id = "00000002-0000-4000-8000-000000000000"

    def metadata(cwd: str, parent: dict[str, object] | None = None) -> dict:
        payload: dict[str, object] = {
            "id": stable, "cwd": cwd, "history_mode": "paginated"
        }
        if parent is not None:
            payload["history_base"] = parent
        return {"type": "session_meta", "payload": payload}

    def encode(rows: list[dict]) -> bytes:
        return b"".join((json.dumps(row) + "\n").encode() for row in rows)

    base = sessions / f"rollout-2026-11-30T02-27-00-{stable}.jsonl"
    prefix = encode([
        metadata("/ancestor"),
        {"type": "event_msg", "payload": {
            "type": "user_message", "message": "earlier check"
        }},
    ])
    base.write_bytes(prefix)
    leaf = sessions / f"rollout-2026-11-30T02-27-00-{stable}_{leaf_id}.jsonl"
    leaf.write_bytes(encode([
        metadata("/current", {
            "thread_id": stable,
            "end_ordinal_exclusive": 2,
            "end_byte_offset": len(prefix),
        }),
        {"type": "event_msg", "payload": {
            "type": "user_message", "message": "current check"
        }},
    ]))
    return home, stable, base, leaf


@pytest.mark.parametrize(
    "database_kind", ["missing-threads", "missing-path", "corrupt"]
)
def test_paginated_database_failure_falls_back_to_unique_leaf(
    paginated_thread: tuple[Path, str, Path, Path], database_kind: str
) -> None:
    home, stable, base, leaf = paginated_thread
    database = home / "state_9.sqlite"
    if database_kind == "corrupt":
        database.write_bytes(b"not a sqlite database")
    else:
        with sqlite3.connect(database) as connection:
            if database_kind == "missing-threads":
                connection.execute("CREATE TABLE unrelated (id TEXT)")
            else:
                connection.execute("CREATE TABLE threads (id TEXT)")

    # The opt-in recovery applies to enumeration, not direct native selection.
    with pytest.raises(ResolverError) as failure:
        enumerate_codex_sessions(home)
    assert failure.value.code in {"invalid_database", "unreadable_database"}
    with pytest.raises(RolloutHistoryError, match="Cannot select native thread"):
        selected_rollout(base)

    result = resolve(stable, "codex", home, fallback_on_database_error=True)
    assert result.kind == "single"
    assert result.records[0].session_id == stable
    assert result.records[0].session_file == str(leaf)
    assert result.records[0].directory == "/current"


def test_database_recovery_option_keeps_healthy_sqlite_selection(
    paginated_thread: tuple[Path, str, Path, Path],
) -> None:
    home, stable, base, leaf = paginated_thread
    with sqlite3.connect(home / "state_9.sqlite") as connection:
        connection.execute(
            "CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, title TEXT)"
        )
        connection.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?)",
            (stable, str(base), "/indexed", "native selection"),
        )

    result = resolve(stable, "codex", home, fallback_on_database_error=True)
    assert result.kind == "single"
    assert result.records[0].session_file == str(base)
    assert result.records[0].directory == "/indexed"
    assert result.records[0].name == "native selection"
    assert selected_rollout(leaf) == base


def test_paginated_leaf_discovery_isolates_deleted_unrelated_rollout(
    paginated_thread: tuple[Path, str, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, stable, base, leaf = paginated_thread
    missing = base.with_name(
        "rollout-2026-11-30T02-27-00-ffffffff-0000-4000-8000-000000000000.jsonl"
    )
    missing.write_bytes(base.read_bytes())
    discovered = [missing, base, leaf]
    missing.unlink()
    monkeypatch.setattr(history_module, "_files", lambda _home: iter(discovered))

    result = resolve(stable, "codex", home)
    assert result.kind == "single"
    assert result.records[0].session_file == str(leaf)


def test_paginated_database_recovery_requires_unique_leaf(
    paginated_thread: tuple[Path, str, Path, Path],
) -> None:
    home, stable, base, leaf = paginated_thread
    with sqlite3.connect(home / "state_9.sqlite") as connection:
        connection.execute("CREATE TABLE unrelated (id TEXT)")
    sibling_id = "00000003-0000-4000-8000-000000000000"
    sibling = base.with_name(
        f"rollout-2026-11-30T02-27-00-{stable}_{sibling_id}.jsonl"
    )
    sibling.write_bytes(leaf.read_bytes())

    with pytest.raises(RolloutHistoryError, match="2 leaves"):
        resolve(stable, "codex", home, fallback_on_database_error=True)


def test_paginated_leaf_discovery_refuses_unreadable_related_continuation(
    paginated_thread: tuple[Path, str, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, stable, base, leaf = paginated_thread
    original = history_module.read_rollout_metadata

    def read_metadata(path: Path) -> dict | None:
        if path == leaf:
            raise PermissionError("current same-thread leaf unreadable")
        return original(path)

    monkeypatch.setattr(history_module, "read_rollout_metadata", read_metadata)
    with pytest.raises(RolloutHistoryError, match="Cannot read related native rollout"):
        selected_rollout(base)
    with pytest.raises(RolloutHistoryError, match="Cannot read related native rollout"):
        resolve(stable, "codex", home)
