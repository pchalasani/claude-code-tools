"""Identify the owning Codex rollout header among replayed ancestor headers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

from .codex_history_chain import codex_thread_id_from_filename


def _is_uuid(value: str) -> bool:
    """Whether the value spells a canonical Codex UUID, ignoring case."""
    try:
        return str(UUID(value)) == value.casefold()
    except ValueError:
        return False


def rollout_filename_ids(path: Path) -> tuple[str, ...]:
    """Return recognized UUIDs in target-first order for a symlink or file."""
    names = (path.resolve().name, path.name) if path.is_symlink() else (path.name,)
    ids = []
    for name in names:
        candidate = codex_thread_id_from_filename(name) or Path(name).stem
        normalized = candidate.casefold()
        if _is_uuid(candidate) and normalized not in ids:
            ids.append(normalized)
    return tuple(ids)


def header_fields(record: dict[str, Any]) -> dict[str, Any] | None:
    """Return identity fields from a modern or legacy rollout header."""
    if record.get("type") == "session_meta":
        payload = record.get("payload")
        return payload if isinstance(payload, dict) else None
    if (
        record.get("type") is None
        and "record_type" not in record
        and isinstance(record.get("id"), str)
        and isinstance(record.get("timestamp"), str)
    ):
        return record
    return None


def header_id(fields: dict[str, Any]) -> str:
    """Read the owning UUID with the older session_id spelling as fallback."""
    fallback = ""
    for key in ("id", "session_id"):
        value = fields.get(key)
        if isinstance(value, str):
            value = value.strip()
            if _is_uuid(value):
                return value
            fallback = fallback or value
    return fallback


def filename_checked_id(
    fields: dict[str, Any], filename_ids: tuple[str, ...]
) -> str | None:
    """Use a legacy session_id alias only when the filename corroborates it."""
    value = fields.get("id")
    candidate = header_id(fields)
    if isinstance(value, str) and value.strip():
        return candidate
    if candidate.casefold() in filename_ids or (
        "id" in fields and not filename_ids and _is_uuid(candidate)
    ):
        return candidate
    return None


def rollout_header_id(
    fields: dict[str, Any], source: Path, *, for_export: bool = False
) -> str:
    """Choose the thread ID, preserving export's historical filename fallback."""
    session_id = header_id(fields)
    if (
        fields.get("history_mode") == "paginated"
        or fields.get("history_base") is not None
    ):
        return session_id
    target = source.resolve() if source.is_symlink() else source
    if for_export and "id" not in fields:
        # Old standalone copies may carry only their parent's session_id.
        # A link named after that parent cannot corroborate the stored ID.
        filename_ids = rollout_filename_ids(source)
        if filename_ids and session_id.casefold() == filename_ids[0]:
            return session_id
        return target.stem
    alternate = fields.get("session_id")
    if isinstance(alternate, str) and _is_uuid(alternate.strip()):
        if (
            _is_uuid(session_id)
            and session_id.casefold() != alternate.strip().casefold()
        ):
            # A valid primary UUID wins when the two spellings disagree.
            return session_id
    # Historical standalone copies sometimes retained the parent's header.
    # Only a canonical rollout target's filename is evidence of a copy.
    target_id = codex_thread_id_from_filename(target.name)
    if target_id and target_id != session_id.casefold():
        return target_id
    return session_id


def owning_header(
    lines: Iterable[str], source: Path | None
) -> tuple[int, dict[str, Any]] | None:
    """Find the source filename's header, falling back to the first header."""
    source_ids = rollout_filename_ids(source) if source is not None else ()
    alias_match = None
    first = None
    first_with_id = None
    first_with_uuid = None
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict):
            continue
        fields = header_fields(record)
        if fields is None:
            continue
        if first is None:
            first = number, record
        session_id = header_id(fields)
        if not session_id:
            continue
        if first_with_id is None:
            first_with_id = number, record
        if _is_uuid(session_id) and first_with_uuid is None:
            first_with_uuid = number, record
            if not source_ids:
                return first_with_uuid
        if source_ids and session_id.casefold() == source_ids[0]:
            return number, record
        if alias_match is None and session_id.casefold() in source_ids:
            alias_match = number, record
    return alias_match or first_with_uuid or first_with_id or first


def rebind_header(record: dict[str, Any], new_id: str) -> None:
    """Replace the identity keys present on a single owning header."""
    fields = header_fields(record)
    if fields is not None:
        for key in ("id", "session_id"):
            if key in fields:
                fields[key] = new_id
