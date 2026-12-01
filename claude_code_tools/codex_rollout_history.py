"""Read native Codex paginated history from its selected immutable rollout.

This module is distributed under the repository MIT license.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_NAME = re.compile(r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(" + _UUID + r")(?:_(" + _UUID + r"))?\.jsonl$")


class RolloutHistoryError(ValueError):
    """An incomplete or ambiguous native lineage must not be ported."""


def extract_session_id_from_filename(filename: str) -> str | None:
    match = _NAME.fullmatch(filename)
    if match:
        return match.group(1)
    # Keep the existing noncanonical/legacy filename behavior.
    match = re.match(r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)\.jsonl$", filename)
    return match.group(1) if match else None


def rollout_id(path: Path) -> str:
    match = _NAME.fullmatch(path.name)
    if not match:
        raise RolloutHistoryError(f"Invalid paginated rollout filename: {path}")
    return (match.group(2) or match.group(1)).lower()


def read_rollout_metadata(path: Path) -> dict[str, Any] | None:
    # Native paginated files begin with this record. Scanning also preserves
    # the older finder behavior when a noncanonical file has leading noise.
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            try:
                record = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record.get("type") == "session_meta" and isinstance(record.get("payload"), dict):
                return record
    return None


def codex_home(path: Path) -> Path | None:
    for parent in path.absolute().parents:
        if parent.name in ("sessions", "archived_sessions"):
            return parent.parent
    return None


def _files(home: Path) -> Iterator[Path]:
    for directory in (home / "sessions", home / "archived_sessions"):
        if directory.is_dir():
            yield from directory.rglob("rollout-*.jsonl")


def _database(home: Path) -> Path | None:
    found = []
    for path in home.glob("state_*.sqlite"):
        match = re.fullmatch(r"state_(\d+)\.sqlite", path.name)
        if match and path.is_file():
            found.append((int(match.group(1)), path))
    return max(found, default=(0, None))[1]


def selected_rollout(path: Path, *, use_database: bool = True) -> Path:
    """Keep native SQLite selection, or find one leaf when it is unavailable.

    The resolver disables database access only after its opted-in recovery
    has already identified a database failure.
    """
    path = path.absolute()
    meta = read_rollout_metadata(path)
    if not meta or meta["payload"].get("history_mode") != "paginated":
        return path
    owner = meta["payload"].get("id")
    if not isinstance(owner, str) or not owner:
        raise RolloutHistoryError(f"Paginated rollout lacks its stable thread id: {path}")
    home = codex_home(path)
    if home is None:
        raise RolloutHistoryError(f"Paginated rollout is outside a Codex home: {path}")
    database = _database(home) if use_database else None
    if database is not None:
        try:
            with sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True) as connection:
                row = connection.execute("SELECT rollout_path FROM threads WHERE id = ? COLLATE NOCASE", (owner,)).fetchone()
        except sqlite3.Error as error:
            raise RolloutHistoryError(f"Cannot select native thread {owner} from {database}: {error}") from error
        if row is not None:
            if not isinstance(row[0], str) or not row[0]:
                raise RolloutHistoryError(f"Native thread {owner} has an invalid rollout path")
            selected = Path(row[0]).expanduser()
            if not selected.is_absolute():
                selected = home / selected
            if not selected.is_file():
                raise RolloutHistoryError(f"Selected native rollout is missing: {selected}")
            selected_meta = read_rollout_metadata(selected)
            selected_owner = selected_meta["payload"].get("id") if selected_meta else None
            if not isinstance(selected_owner, str) or selected_owner.lower() != owner.lower():
                raise RolloutHistoryError(f"Selected native rollout belongs to another thread: {selected}")
            return selected.absolute()
    candidates: dict[str, tuple[Path, dict[str, Any]]] = {}
    for file in _files(home):
        try:
            item = read_rollout_metadata(file)
        except OSError as error:
            filename_owner = extract_session_id_from_filename(file.name)
            if isinstance(filename_owner, str) and filename_owner.casefold() == owner.casefold():
                raise RolloutHistoryError(f"Cannot read related native rollout {file}: {error}") from error
            # Only unrelated unreadable files can be omitted from selection.
            continue
        item_owner = item["payload"].get("id") if item else None
        if item and item["payload"].get("history_mode") == "paginated" and isinstance(item_owner, str) and item_owner.casefold() == owner.casefold():
            key = rollout_id(file)
            if key in candidates and candidates[key][0] != file:
                raise RolloutHistoryError(f"Duplicate immutable rollout {key}")
            candidates[key] = (file, item)
    parents = set()
    for file, item in candidates.values():
        parent = item["payload"].get("history_base")
        if parent is not None:
            parents.add(_position(parent, file)[0])
    leaves = [file for key, (file, _) in candidates.items() if key not in parents]
    if len(leaves) != 1:
        raise RolloutHistoryError(f"Cannot select current rollout for {owner}: {len(leaves)} leaves; use native SQLite selection")
    return leaves[0].absolute()


@dataclass(frozen=True)
class _Segment:
    path: Path
    start_ordinal: int
    byte_limit: int | None
    end_ordinal: int | None


def _position(value: Any, path: Path) -> tuple[str, int, int]:
    if not isinstance(value, dict) or not isinstance(value.get("thread_id"), str):
        raise RolloutHistoryError(f"Invalid history_base in {path}")
    ordinal, offset = value.get("end_ordinal_exclusive"), value.get("end_byte_offset")
    if type(ordinal) is not int or type(offset) is not int or min(ordinal, offset) < 0:
        raise RolloutHistoryError(f"Invalid exclusive history bounds in {path}")
    return value["thread_id"].lower(), ordinal, offset


def _lineage(leaf: Path) -> tuple[dict[str, Any], list[_Segment]]:
    home = codex_home(leaf)
    assert home is not None
    paths: dict[str, list[Path]] = {}
    for path in _files(home):
        try:
            key = rollout_id(path)
        except RolloutHistoryError:
            continue
        paths.setdefault(key, []).append(path.absolute())
    leaf_meta = read_rollout_metadata(leaf)
    assert leaf_meta is not None
    current = leaf
    seen: set[str] = set()
    reverse: list[_Segment] = []
    byte_limit = end_ordinal = None
    while True:
        key = rollout_id(current)
        if key in seen:
            raise RolloutHistoryError(f"Cycle in native rollout lineage at {key}")
        seen.add(key)
        meta = read_rollout_metadata(current)
        if not meta or meta["payload"].get("history_mode") != "paginated":
            raise RolloutHistoryError(f"Ancestor is not a paginated native rollout: {current}")
        parent = meta["payload"].get("history_base")
        position = _position(parent, current) if parent is not None else None
        start = position[1] + 1 if position else 1
        reverse.append(_Segment(current, start, byte_limit, end_ordinal))
        if position is None:
            break
        parent_id, end_ordinal, byte_limit = position
        matches = paths.get(parent_id, [])
        if len(matches) != 1:
            raise RolloutHistoryError(f"Missing or ambiguous ancestor rollout {parent_id} referenced by {current}")
        current = matches[0]
    return leaf_meta, list(reversed(reverse))


@dataclass(frozen=True)
class RolloutHistory:
    """One selected path, metadata and immutable prefix limits per port."""
    selected: Path
    metadata: dict[str, Any] | None
    segments: tuple[_Segment, ...] = ()


def bind_rollout_history(path: Path) -> RolloutHistory:
    selected = selected_rollout(path)
    meta = read_rollout_metadata(selected)
    if not meta or meta["payload"].get("history_mode") != "paginated":
        return RolloutHistory(selected, meta)
    meta, segments = _lineage(selected)
    # Freeze the selected leaf's readable prefix too: a later append or native
    # SQLite selection update cannot change the second streaming pass.
    bounded = tuple(_Segment(x.path, x.start_ordinal,
        x.path.stat().st_size if x.byte_limit is None else x.byte_limit,
        x.end_ordinal) for x in segments)
    return RolloutHistory(selected, meta, bounded)


def iter_rollout_records(path: Path, *, history: RolloutHistory | None = None) -> Iterator[dict[str, Any]]:
    """Yield records from one bound source without repeating native selection."""
    history = history or bind_rollout_history(path)
    selected, meta = history.selected, history.metadata
    if not meta or meta["payload"].get("history_mode") != "paginated":
        # Preserve the existing tolerant one-file reader for older sessions.
        with selected.open("r", encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                try:
                    record = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(record, dict):
                    yield record
        return
    yield meta
    for segment in history.segments:
        size = segment.path.stat().st_size
        limit = size if segment.byte_limit is None else segment.byte_limit
        if limit > size:
            raise RolloutHistoryError(f"Ancestor {segment.path} has {size} decoded bytes, requires {limit}")
        count = 0
        with segment.path.open("rb") as stream:
            while stream.tell() < limit:
                raw = stream.readline(limit - stream.tell())
                if not raw.endswith(b"\n") and limit != size:
                    raise RolloutHistoryError(f"Exclusive byte boundary splits a JSONL record in {segment.path}")
                try:
                    record = json.loads(raw.decode("utf-8"))
                except (UnicodeError, ValueError, RecursionError) as error:
                    raise RolloutHistoryError(f"Invalid native record in {segment.path}: {error}") from error
                count += 1
                if not isinstance(record, dict):
                    raise RolloutHistoryError(f"Native record is not an object in {segment.path}")
                # One physical header per source, but only the selected leaf
                # owns project/provider metadata in the stitched transcript.
                if count != 1:
                    yield record
        if segment.end_ordinal is not None and segment.start_ordinal - 1 + count != segment.end_ordinal:
            raise RolloutHistoryError(f"Byte/ordinal boundary disagreement in {segment.path}")
