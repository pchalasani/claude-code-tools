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


def rollout_filename_id(path: Path) -> str | None:
    """Return the UUID of the physical rollout, independent of its aliases."""
    target = path.resolve() if path.is_symlink() else path
    candidate = codex_thread_id_from_filename(target.name) or target.stem
    return candidate.casefold() if _is_uuid(candidate) else None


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
    fields: dict[str, Any], filename_id: str | None
) -> str | None:
    """Use a legacy session_id alias only when the filename corroborates it."""
    value = fields.get("id")
    candidate = header_id(fields)
    if isinstance(value, str) and value.strip():
        return candidate
    if candidate.casefold() == filename_id or (
        "id" in fields and filename_id is None and _is_uuid(candidate)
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
    target_id = codex_thread_id_from_filename(target.name)
    if for_export and "id" not in fields:
        # Old standalone copies may carry only their parent's session_id.
        # A link named after that parent cannot corroborate the stored ID.
        if _is_uuid(session_id) and target_id in (None, session_id.casefold()):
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
    if target_id and target_id != session_id.casefold():
        return target_id
    return session_id


def owning_header(
    lines: Iterable[str], source: Path | None
) -> tuple[int, dict[str, Any]] | None:
    """Match the physical filename, then prefer a header without a known child."""
    target = source.resolve() if source is not None and source.is_symlink() else source
    canonical_id = codex_thread_id_from_filename(target.name) if target else None
    source_id = rollout_filename_id(target) if target else None
    first = None
    first_with_id = None
    headers_by_id: dict[str, tuple[int, dict[str, Any]]] = {}
    unnamed_children: dict[str, tuple[int, dict[str, Any]]] = {}
    parent_ids: set[str] = set()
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
        identity = session_id.casefold()
        parent = fields.get("forked_from_id")
        if isinstance(parent, str):
            parent = parent.strip().casefold()
            if _is_uuid(parent) and parent != identity:
                parent_ids.add(parent)
                if not _is_uuid(identity):
                    unnamed_children.setdefault(parent, (number, record))
        if not session_id:
            continue
        if first_with_id is None:
            first_with_id = number, record
        if identity == canonical_id:
            return number, record
        if _is_uuid(identity):
            headers_by_id.setdefault(identity, (number, record))
    # A bare UUID filename is also used for backups. It can break a tie,
    # but cannot make an explicitly replayed parent the owner.
    if source_id and source_id in headers_by_id and source_id not in parent_ids:
        return headers_by_id[source_id]
    for identity, header in headers_by_id.items():
        if identity not in parent_ids:
            return header
    for parent, header in unnamed_children.items():
        if parent in headers_by_id:
            return header
    return next(iter(headers_by_id.values()), first_with_id or first)


def rebind_header(record: dict[str, Any], new_id: str) -> None:
    """Rebind the owning header, using id when neither spelling exists."""
    fields = header_fields(record)
    if fields is None:
        return
    if "id" in fields or "session_id" not in fields:
        fields["id"] = new_id
    if "session_id" in fields:
        fields["session_id"] = new_id
