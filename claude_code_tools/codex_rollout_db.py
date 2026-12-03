"""Locate Codex's selected rollout in its local SQLite state."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path


def codex_state_database(home: Path) -> Path | None:
    """Return the highest-numbered Codex state database, if present."""
    candidates: list[tuple[int, Path]] = []
    for path in home.glob("state_*.sqlite"):
        match = re.fullmatch(r"state_(\d+)\.sqlite", path.name)
        if match and path.is_file():
            candidates.append((int(match.group(1)), path))
    return max(candidates)[1] if candidates else None


def codex_rollout_path(raw_path: object, home: Path) -> Path | None:
    """Normalize a rollout path read from the Codex database."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = home / path
        return path.resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def selected_rollout_path(home: Path, thread_id: str) -> Path | None:
    """Return the path in the thread row, or None for an unindexed thread."""
    database = codex_state_database(home)
    if database is None:
        return None
    uri = database.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        row = connection.execute(
            "SELECT rollout_path FROM threads WHERE id = ?",
            (thread_id,),
        ).fetchone()
        if row is None:
            # The native UUID spelling hits the primary key. Older rows can
            # use a different case, so pay for a case-insensitive scan on miss.
            row = connection.execute(
                "SELECT rollout_path FROM threads WHERE id = ? COLLATE NOCASE",
                (thread_id,),
            ).fetchone()
    if row is None:
        return None
    selected = codex_rollout_path(row[0], home)
    if selected is None or not selected.is_file():
        raise ValueError(
            f"Missing or invalid selected rollout for {thread_id}: {row[0]}"
        )
    return selected
