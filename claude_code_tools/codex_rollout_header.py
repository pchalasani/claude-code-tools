"""Identify the owning Codex rollout header among replayed ancestor headers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple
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
    """Check an alternate UUID against the filename or a renamed fork's lineage."""
    value = fields.get("id")
    candidate = header_id(fields)
    if isinstance(value, str) and value.strip():
        return candidate
    parents = _parent_ids(fields)
    if candidate.casefold() == filename_id or (
        _is_uuid(candidate)
        and (
            filename_id in parents
            or (filename_id is None and ("id" in fields or parents))
        )
    ):
        return candidate
    return None


def rollout_header_id(
    fields: dict[str, Any], source: Path, filename_is_ancestor: bool,
    *, for_export: bool = False,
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
    if filename_is_ancestor and _is_uuid(session_id):
        return session_id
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


class CodexRolloutIdentityError(ValueError):
    """A copy cannot safely rebind the owning rollout header."""


class RolloutHeader(NamedTuple):
    """A selected header and its relation to the physical filename."""

    line: int
    record: dict[str, Any]
    filename_is_ancestor: bool


def _parent_ids(fields: dict[str, Any]) -> set[str]:
    """Read native fork and subagent lineage from a session header."""
    parents = [fields.get("forked_from_id"), fields.get("parent_thread_id")]
    source = fields.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    if isinstance(spawn, dict):
        parents.append(spawn.get("parent_thread_id"))
    identity = header_id(fields).casefold()
    return {
        parent.strip().casefold()
        for parent in parents
        if isinstance(parent, str)
        and _is_uuid(parent.strip())
        and parent.strip().casefold() != identity
    }


def _has_ancestor(
    record: dict[str, Any], ancestor: str,
    headers: dict[str, tuple[int, dict[str, Any]]],
) -> bool:
    """Follow parent references from the selected header, including nested forks."""
    pending = _parent_ids(header_fields(record) or {})
    seen: set[str] = set()
    while pending:
        parent = pending.pop()
        if parent == ancestor:
            return True
        seen.add(parent)
        if parent in headers:
            fields = header_fields(headers[parent][1])
            pending.update(_parent_ids(fields or {}) - seen)
    return False


def owning_header(
    lines: Iterable[str | bytes], source: Path | None, *, for_copy: bool = False
) -> RolloutHeader | None:
    """Find the owning header, refusing ambiguous writes to a new copy."""
    target = source.resolve() if source is not None and source.is_symlink() else source
    source_id = rollout_filename_id(target) if target else None
    first = None
    header_count = 0
    unreadable_record = False
    has_legacy_content = False
    first_with_id = None
    headers_by_id: dict[str, tuple[int, dict[str, Any]]] = {}
    unnamed: list[tuple[int, dict[str, Any]]] = []
    parent_ids: set[str] = set()
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            if line.strip():
                unreadable_record = True
            continue
        if not isinstance(record, dict):
            continue
        fields = header_fields(record)
        if (
            for_copy and record.get("type") is None and "record_type" not in record
            and ("id" in record or "timestamp" in record)
            and (
                fields is None or not fields["id"].strip()
                or not fields["timestamp"].strip()
            )
        ):
            unreadable_record = True
            continue
        if fields is None:
            if record.get("type") == "session_meta":
                unreadable_record = True
            elif for_copy and not has_legacy_content:
                from .port_codex_to_claude import _extract_item_payload

                has_legacy_content = (
                    record.get("record_type") == "state"
                    or _extract_item_payload(record) is not None
                )
            continue
        header_count += 1
        if first is None:
            first = number, record
        identity = header_id(fields).casefold()
        parents = _parent_ids(fields)
        parent_ids.update(parents)
        if _is_uuid(identity):
            headers_by_id.setdefault(identity, (number, record))
        else:
            unnamed.append((number, record))
        if identity and first_with_id is None:
            first_with_id = number, record

    # A backup can retain its parent's filename even in canonical rollout form.
    selected = headers_by_id.get(source_id) if source_id else None
    if source_id in parent_ids:
        selected = None
    leaves = [
        header for sid, header in headers_by_id.items() if sid not in parent_ids
    ]
    if for_copy and selected is None:
        if first is None:
            raise CodexRolloutIdentityError(
                "Cannot identify the owning Codex session header: "
                "the transcript contains no usable session header."
            )
        # One historical header can be rebound even when its ID is malformed.
        # In a multi-header history only a unique leaf can represent the copy.
        if unreadable_record or (header_count > 1 and len(leaves) + len(unnamed) != 1):
            raise CodexRolloutIdentityError(
                "Cannot identify the owning Codex session header: "
                "the transcript has no unique owning header. "
                "Use the original rollout with its matching filename."
            )
    if selected is None:
        if leaves or unnamed:
            selected = (leaves or unnamed)[0]
        else:
            selected = next(iter(headers_by_id.values()), first_with_id or first)
    if selected is None:
        return None
    record = selected[1]
    if for_copy and record.get("type") is None and not (
        isinstance(record.get("git"), dict)
        or isinstance(record.get("instructions"), str)
        or has_legacy_content
    ):
        raise CodexRolloutIdentityError(
            "The legacy Codex header has no metadata or transcript content."
        )
    has_ancestor = (
        not for_copy and source_id is not None and source_id in parent_ids
        and _has_ancestor(selected[1], source_id, headers_by_id)
    )
    return RolloutHeader(*selected, has_ancestor)


def rebind_header(record: dict[str, Any], new_id: str) -> None:
    """Rebind the owning header, using id when neither spelling exists."""
    fields = header_fields(record)
    if fields is None:
        return
    if "id" in fields or "session_id" not in fields:
        fields["id"] = new_id
    if "session_id" in fields:
        fields["session_id"] = new_id
