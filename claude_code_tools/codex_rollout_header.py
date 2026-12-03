"""Identify the owning Codex rollout header among replayed ancestor headers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .session_utils import get_session_uuid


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
        and (
            isinstance(record.get("git"), dict)
            or isinstance(record.get("instructions"), str)
        )
    ):
        return record
    return None


def header_id(fields: dict[str, Any]) -> str:
    """Read the owning UUID with the older session_id spelling as fallback."""
    for key in ("id", "session_id"):
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def filename_checked_id(fields: dict[str, Any], filename_id: str | None) -> str | None:
    """Use a legacy session_id alias only when the filename corroborates it."""
    value = fields.get("id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    candidate = header_id(fields)
    if filename_id and candidate.casefold() == filename_id.casefold():
        return candidate
    return None


def owning_header(
    lines: Iterable[str], source: Path | None
) -> tuple[int, dict[str, Any]] | None:
    """Find the source filename's header, falling back to the first header."""
    source_id = get_session_uuid(source.name).casefold() if source else None
    target_id = source_id
    if source and source.is_symlink():
        target_id = get_session_uuid(source.resolve().name).casefold()
    alias_match = None
    first = None
    first_with_id = None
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
        if target_id is None or session_id.casefold() == target_id:
            return number, record
        if alias_match is None and session_id.casefold() == source_id:
            alias_match = number, record
    return alias_match or first_with_id or first


def rebind_header(record: dict[str, Any], new_id: str) -> None:
    """Replace the identity keys present on a single owning header."""
    fields = header_fields(record)
    if fields is not None:
        for key in ("id", "session_id"):
            if key in fields:
                fields[key] = new_id
