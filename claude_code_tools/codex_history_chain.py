"""Read Codex sessions whose history spans several rollout files.

Codex 0.171+ stores a long session as a chain of rollout files
("paginated history"): one base file plus segment files.

- Base: ``rollout-<ts>-<THREAD>.jsonl``
- Segment: ``rollout-<ts>-<THREAD>_<ROLLOUT>.jsonl``

Line 1 of every segment is a ``session_meta`` record whose payload
carries ``history_base = {"thread_id": <parent rollout id>,
"end_ordinal_exclusive": N, "end_byte_offset": B}``. The parent
rollout id is the previous segment's rollout id, or the thread id for
the base file. Only the bytes ``[0, B)`` of the parent belong to this
lineage; anything the parent holds past ``B`` (an interrupted turn
that was later rewound, for example) is not part of the history.

Each rollout contributes only its local delta: Codex drops the
``session_meta`` record of every segment and keeps one canonical
session meta. A Claude port follows the live writer or SQLite selection.
Other file operations identify the current rollout by
(filename timestamp, rollout id), matching Codex's own
``find_thread_path_by_id_str``. All of this mirrors the Codex source
(``codex-rs/rollout/src/list.rs`` and
``codex-rs/thread-store/src/local/model_context.rs``, tag
``rust-v0.171.0``).

The base file is the session's handle throughout this package:
lookups, listings and the search index all name the base file, and
every reader that needs the full history passes that path to
:func:`resolve_codex_history`. A non-paginated rollout resolves to
itself and is read exactly as before.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional, Union

from claude_code_tools import codex_live_rollout
from claude_code_tools.codex_rollout_db import selected_rollout_path

_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_ROLLOUT_NAME = re.compile(
    rf"^rollout-(\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}})-"
    rf"({_UUID})(?:_({_UUID}))?\.jsonl$"
)
# Directories under a Codex home that hold rollout files.
_ROLLOUT_DIRS = ("sessions", "archived_sessions")
# session_meta keys that tie a rollout into a paginated chain.
_PAGINATION_META_KEYS = ("history_base", "history_mode")
# A session_meta line names its type within its first few hundred
# bytes; only lines passing this cheap check are JSON-parsed.
_META_PROBE = b'"session_meta"'
_META_PROBE_BYTES = 256


class CodexHistoryChainError(ValueError):
    """A paginated Codex session's history chain is broken.

    Raised instead of silently reading a partial history: the message
    names the missing or inconsistent file. It subclasses ValueError
    so callers that already report malformed-session errors surface
    it to the user.
    """


@dataclass(frozen=True)
class CodexRolloutName:
    """The parsed parts of a Codex rollout filename.

    Attributes:
        timestamp: The ``YYYY-MM-DDTHH-MM-SS`` filename timestamp.
        thread_id: The session (thread) id.
        rollout_id: The rollout id; equals ``thread_id`` for a base
            file.
        has_segment_suffix: Whether the filename includes a second UUID.
    """

    timestamp: str
    thread_id: str
    rollout_id: str
    has_segment_suffix: bool = False

    @property
    def is_segment(self) -> bool:
        """Whether this names a segment, including a repeated UUID suffix."""
        return self.has_segment_suffix or self.rollout_id != self.thread_id


@dataclass(frozen=True)
class ChainLink:
    """One rollout file of a history chain.

    Attributes:
        path: The rollout file.
        end_byte_offset: Read only bytes ``[0, end_byte_offset)``;
            None reads the whole file (the newest link, still live).
    """

    path: Path
    end_byte_offset: Optional[int]


@dataclass(frozen=True)
class CodexHistory:
    """A resolved Codex session history, oldest rollout first.

    Attributes:
        links: The chain's rollout files, base first, newest last.
    """

    links: tuple[ChainLink, ...]

    @property
    def base_path(self) -> Path:
        """The oldest rollout file of the chain."""
        return self.links[0].path

    @property
    def newest_path(self) -> Path:
        """The current (newest) rollout file of the chain."""
        return self.links[-1].path

    @property
    def is_paginated(self) -> bool:
        """Whether the history is not simply one base rollout file.

        True when it spans several files, and also when its only file
        is a segment (a root segment written after a revert to before
        the first turn): the session's base file then holds none of
        the history, so readers must follow the chain, not the base.
        """
        if len(self.links) != 1:
            return True
        name = parse_codex_rollout_name(self.links[0].path.name)
        return name is not None and name.is_segment

    def iter_text_lines(self) -> Iterator[str]:
        """Yield the history's JSONL lines as text, in order.

        A single-file history is read exactly as a plain text-mode
        file read (UTF-8, undecodable bytes replaced). For a chain,
        each link is read up to its ``end_byte_offset`` and the
        ``session_meta`` records of every link after the first are
        dropped, as Codex does when it replays a lineage.

        Yields:
            Each line, including its trailing newline when present.
        """
        if not self.is_paginated:
            with open(
                self.links[0].path, "r", encoding="utf-8", errors="replace"
            ) as f:
                yield from f
            return
        newest = parse_codex_rollout_name(self.newest_path.name)
        base = parse_codex_rollout_name(self.base_path.name)
        keep_base_meta = (
            newest is not None
            and base is not None
            and base.thread_id == newest.thread_id
        )
        if not keep_base_meta:
            # A reverted rollout's single-ID filename can change while its
            # session_meta still identifies the base's stable thread.
            owner = paginated_thread_id(self.newest_path)
            keep_base_meta = owner is not None and owner == paginated_thread_id(
                self.base_path
            )
        if not keep_base_meta:
            # A paginated fork: the oldest links belong to the source
            # thread, so the canonical meta is the newest rollout's.
            meta_line = _first_line(self.newest_path)
            if _is_session_meta_line(meta_line):
                yield meta_line.decode("utf-8", errors="replace")
        for index, link in enumerate(self.links):
            for raw in _iter_bounded_lines(link):
                if (index > 0 or not keep_base_meta) and (
                    _is_session_meta_line(raw)
                ):
                    continue
                yield raw.decode("utf-8", errors="replace")


def parse_codex_rollout_name(name: str) -> Optional[CodexRolloutName]:
    """Parse a Codex rollout filename (base or segment).

    Args:
        name: A filename such as ``rollout-<ts>-<id>.jsonl`` or
            ``rollout-<ts>-<id>_<segment>.jsonl``.

    Returns:
        The parsed name, or None if ``name`` is not a rollout name.
    """
    match = _ROLLOUT_NAME.match(name)
    if match is None:
        return None
    timestamp, thread_id, rollout_id = match.groups()
    return CodexRolloutName(
        timestamp=timestamp,
        thread_id=thread_id.lower(),
        rollout_id=(rollout_id or thread_id).lower(),
        has_segment_suffix=rollout_id is not None,
    )


def is_codex_segment_file(path: Union[str, Path]) -> bool:
    """Whether a path names a paginated-history segment file.

    Segment files are links of a session whose base file is the
    session's handle, so listings and indexes skip them.

    Args:
        path: A file path or name.

    Returns:
        True for ``rollout-<ts>-<id>_<segment>.jsonl`` names.
    """
    parsed = parse_codex_rollout_name(Path(path).name)
    return parsed is not None and parsed.is_segment


def codex_thread_id_from_filename(name: str) -> Optional[str]:
    """Extract the session (thread) id from a rollout filename.

    Args:
        name: A rollout filename or stem (``.jsonl`` optional).

    Returns:
        The thread id (never a segment's rollout id), or None.
    """
    if not name.endswith(".jsonl"):
        name = f"{name}.jsonl"
    parsed = parse_codex_rollout_name(name)
    return parsed.thread_id if parsed is not None else None


def codex_thread_files(session_file: Union[str, Path]) -> list[Path]:
    """List every rollout file of the session that owns a file.

    Searches the ``sessions`` and ``archived_sessions`` trees of the
    Codex home holding ``session_file`` (or just its directory when
    it lives outside a Codex home). A non-rollout name yields only
    itself.

    Args:
        session_file: Any rollout file of the session.

    Returns:
        The session's base and segment files, sorted by path.
    """
    path = Path(session_file)
    parsed = parse_codex_rollout_name(path.name)
    if parsed is None:
        return [path]
    # sessions/ first, then archived_sessions/, each sorted, so the
    # first base listed is the live one.
    roots = _search_roots(path)
    files = {_absolute(path)}
    files.update(
        candidate
        for candidate, name in _iter_rollouts(roots, parsed.thread_id)
        if name.thread_id == parsed.thread_id
    )

    def rank(file: Path) -> tuple[int, Path]:
        """Order files by search root, then by path."""
        index = next(
            (i for i, (root, _) in enumerate(roots) if root in file.parents),
            len(roots),
        )
        return index, file

    return sorted(files, key=rank)


def resolve_codex_history(
    session_file: Union[str, Path, CodexHistory], *, use_selected_rollout: bool = False
) -> CodexHistory:
    """Resolve the full, ordered history of a Codex session.

    Given any rollout file of a session (normally its base file),
    finds the session's newest rollout and walks ``history_base``
    back to the base. A rollout that is not paginated resolves to
    itself without any directory scan.

    Args:
        session_file: A rollout file, or an already resolved history
            (returned unchanged).
        use_selected_rollout: For ports, follow the native thread selection.
            File management retains its filesystem-based view of the chain.

    Returns:
        The resolved history.

    Raises:
        CodexHistoryChainError: If a rollout named by
            ``history_base`` cannot be found, an offset lies past the
            end of its file or inside a line, or the chain loops.
    """
    if isinstance(session_file, CodexHistory):
        return session_file
    path = Path(session_file)
    parsed = parse_codex_rollout_name(path.name)
    if parsed is None:
        return CodexHistory((ChainLink(path, None),))
    meta = _read_session_meta(path)
    if not (use_selected_rollout or parsed.is_segment or _is_paginated_meta(meta)):
        return CodexHistory((ChainLink(path, None),))

    with codex_listing_snapshot():
        return _resolve_paginated(_absolute(path), parsed, meta, use_selected_rollout)


def paginated_thread_id(path: Path) -> str | None:
    """Read a paginated rollout's stable thread ID from its header."""
    name = parse_codex_rollout_name(path.name)
    meta = _read_session_meta(path)
    if not ((name and name.is_segment) or _is_paginated_meta(meta)):
        return None
    return _metadata_thread_id(meta)


def _metadata_thread_id(meta: dict | None) -> str | None:
    """Extract the stable thread UUID from a paginated header."""
    if meta is None:
        return None
    owner = meta.get("id")
    if not isinstance(owner, str) or not owner:
        owner = meta.get("session_id")
    if isinstance(owner, str) and re.fullmatch(_UUID, owner):
        return owner.lower()
    return None


def _disk_leaf(roots: list[tuple[Path, bool]], thread_id: str) -> Path:
    """Recover a unique unindexed leaf, including single-ID revert filenames."""
    files: dict[Path, str] = {}
    parents: set[str] = set()
    for root, recursive in roots:
        for key, entries in _listing(root, recursive).items():
            for path, name in entries:
                # Each segment is indexed twice. Only visit its rollout-ID entry.
                if name.rollout_id != key or not path.is_file():
                    continue
                if name.is_segment and name.thread_id != thread_id:
                    continue
                meta = _read_session_meta(path)
                if not name.is_segment and meta and not _is_paginated_meta(meta):
                    continue
                if _metadata_thread_id(meta) != thread_id:
                    if name.thread_id == thread_id and meta is None:
                        raise CodexHistoryChainError(
                            f"Unreadable rollout header: {path}"
                        )
                    continue
                files[path] = name.rollout_id
                base = _history_base(path, meta)
                if base is not None:
                    parents.add(base[0])
    leaves = [path for path, rollout_id in files.items() if rollout_id not in parents]
    if len(leaves) != 1:
        for parent in sorted(parents - set(files.values())):
            if _find_rollout(roots, parent) is None:
                raise CodexHistoryChainError(
                    f"Codex session history is incomplete: missing ancestor {parent}"
                )
        raise CodexHistoryChainError(
            f"Cannot select a unique rollout for {thread_id}: {len(leaves)} leaves"
        )
    return leaves[0]


def _selected_leaf(
    roots: list[tuple[Path, bool]], thread_id: str, plain_fallback: Path | None
) -> Path:
    """Prefer native selection, then a plain file or a unique paginated chain."""
    if roots[0][1]:
        home = roots[0][0].parent
        try:
            selected = codex_live_rollout.live_rollout_path(home, thread_id)
            if selected is None:
                selected = selected_rollout_path(home, thread_id)
        except sqlite3.Error:
            # A damaged state database cannot identify a leaf. Port only a
            # unique disk lineage, as for an unindexed paginated thread.
            selected = None
        except (OSError, ValueError) as error:
            raise CodexHistoryChainError(
                f"Cannot select Codex rollout for {thread_id}: {error}"
            ) from error
        if selected is not None:
            leaf = selected.resolve()
            if not any(leaf.is_relative_to(root.resolve()) for root, _ in roots):
                raise CodexHistoryChainError(
                    f"Selected rollout {selected} is outside Codex home {home}"
                )
            name = parse_codex_rollout_name(selected.name)
            meta = _read_session_meta(selected)
            # Plain legacy rollouts use filename identity: an inline fork
            # can begin with its parent's header, or have no session_meta.
            owner = None
            if name is not None:
                if name.is_segment or _is_paginated_meta(meta):
                    owner = _metadata_thread_id(meta)
                    if name.is_segment and name.thread_id != owner:
                        owner = None
                else:
                    owner = name.thread_id
            if owner != thread_id:
                raise CodexHistoryChainError(
                    f"Selected rollout {selected} does not belong to {thread_id}"
                )
            return selected
    if plain_fallback is not None:
        return plain_fallback
    return _disk_leaf(roots, thread_id)


def _resolve_paginated(
    path: Path, parsed: CodexRolloutName, meta: dict | None, use_selected_rollout: bool
) -> CodexHistory:
    """Walk the parent references from the requested leaf within one listing."""
    roots = _search_roots(path)
    thread_files = {}
    if use_selected_rollout:
        paginated = parsed.is_segment or _is_paginated_meta(meta)
        header_id = _metadata_thread_id(meta) if paginated else None
        if parsed.is_segment and header_id != parsed.thread_id:
            raise CodexHistoryChainError(
                f"Rollout {path} does not belong to its filename thread "
                f"{parsed.thread_id}: header identifies {header_id!r}"
            )
        thread_id = header_id or parsed.thread_id
        newest_path = _selected_leaf(roots, thread_id, None if paginated else path)
    else:
        # Prefer the supplied file to another copy with the same rollout ID.
        thread_files[parsed.rollout_id] = (path, parsed)
        for candidate, name in _iter_rollouts(roots, parsed.thread_id):
            if name.thread_id == parsed.thread_id:
                thread_files.setdefault(name.rollout_id, (candidate, name))
        newest_path, _ = max(
            thread_files.values(),
            key=lambda item: (item[1].timestamp, item[1].rollout_id),
        )

    links = [ChainLink(newest_path, None)]
    seen = {newest_path.resolve()}
    current = newest_path
    while True:
        base = _history_base(current, meta if current == _absolute(path) else None)
        if base is None:
            current_name = parse_codex_rollout_name(current.name)
            if (
                current_name is not None
                and current_name.is_segment
                and _read_session_meta(current) is None
            ):
                # A segment whose session_meta is unreadable (e.g. a torn
                # first line) must not pass for a complete history. One
                # with a readable meta and no history_base is a root:
                # Codex writes those after a revert to before turn one.
                raise CodexHistoryChainError(
                    f"Codex session history is incomplete: segment "
                    f"{current} has no readable session_meta"
                )
            break
        parent_id, offset = base
        found = thread_files.get(parent_id)
        if use_selected_rollout:
            parent = _find_rollout(roots, parent_id, require_unique=True)
        else:
            parent = found[0] if found else _find_rollout(roots, parent_id)
        if parent is None:
            raise CodexHistoryChainError(
                f"Codex session history is incomplete: rollout "
                f"{parent_id} (named by history_base in {current}) "
                f"was not found under "
                f"{', '.join(str(root) for root, _ in roots)}"
            )
        if parent.resolve() in seen:
            raise CodexHistoryChainError(
                f"Codex session history loops back to {parent} "
                f"(named by history_base in {current})"
            )
        seen.add(parent.resolve())
        _check_offset(parent, offset, current)
        links.append(ChainLink(parent, offset))
        current = parent
    links.reverse()
    return CodexHistory(tuple(links))


def write_flat_codex_history(
    session_file: Union[str, Path, CodexHistory], dest: Path
) -> None:
    """Write a session's full history to one ordinary rollout file.

    A non-paginated rollout is copied unchanged (with its metadata).
    A paginated history is written as a single file: every link's
    lines in order, with ``history_base`` and ``history_mode`` removed
    from the copied ``session_meta`` so the result is a standalone,
    non-paginated rollout. The chain is resolved before ``dest`` is
    opened, so a broken chain leaves ``dest`` untouched.

    Args:
        session_file: A rollout file or resolved history.
        dest: The file to write.

    Raises:
        CodexHistoryChainError: If the history chain is broken.
    """
    import shutil
    import tempfile

    history = resolve_codex_history(session_file)
    if not history.is_paginated:
        shutil.copy2(history.base_path, dest)
        return
    dest = Path(dest)
    own_files = [link.path for link in history.links]
    if not isinstance(session_file, CodexHistory):
        own_files += codex_thread_files(session_file)
    if dest.is_symlink():
        dest = dest.resolve()  # update the link's target, as copy2 does
    if dest.exists() and not os.access(dest, os.W_OK):
        # copy2 would fail to open it; a rename would silently replace it.
        raise PermissionError(f"Destination is not writable: {dest}")
    if dest.exists() and any(
        os.path.samefile(dest, own) for own in own_files if own.exists()
    ):
        raise ValueError(f"Cannot copy a session onto its own file: {dest}")
    if dest.exists() and len(codex_thread_files(dest)) > 1:
        # Replacing a link of another chain would shift the byte
        # offsets its segments inherit.
        raise ValueError(f"Destination is part of a Codex session chain: {dest}")
    # Write a sibling temp file, then rename: dest is never left
    # half-written; permissions are set before it is renamed into place.
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            for line in history.iter_text_lines():
                raw = line.encode("utf-8", errors="replace")
                if _is_session_meta_line(raw):
                    data = json.loads(raw)
                    payload = data.get("payload")
                    if isinstance(payload, dict):
                        for key in _PAGINATION_META_KEYS:
                            payload.pop(key, None)
                    line = json.dumps(data, ensure_ascii=False) + "\n"
                out.write(line)
        # The copy holds every link's content: give it the newest
        # link's metadata and only the permission bits all links share,
        # so no link's private turns become more readable.
        # (mkstemp made it 0600; it never becomes more open than that
        # intersection, even briefly.)
        mode = 0o777
        for link in history.links:
            mode &= link.path.stat().st_mode
        os.chmod(tmp, mode & 0o777)
        newest = history.newest_path.stat()
        os.utime(tmp, ns=(newest.st_atime_ns, newest.st_mtime_ns))
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def is_codex_single_file(session_file: Union[str, Path]) -> bool:
    """Whether a session's history lives in this one rollout file.

    False for a segment, for a base that has segments, and for a
    paginated rollout whose chain cannot be resolved -- every case in
    which rewriting the file in place could corrupt a history chain.

    Args:
        session_file: A rollout file.

    Returns:
        True only for a self-contained rollout.
    """
    try:
        history = resolve_codex_history(session_file)
    except CodexHistoryChainError:
        return False
    return not history.is_paginated


def iter_codex_history_lines(
    session_file: Union[str, Path, CodexHistory],
) -> Iterator[str]:
    """Yield the full history of a Codex session as text lines.

    Shorthand for ``resolve_codex_history(f).iter_text_lines()``.

    Args:
        session_file: A rollout file or resolved history.

    Yields:
        Each JSONL line of the session's history, in order.

    Raises:
        CodexHistoryChainError: If the history chain is broken.
    """
    yield from resolve_codex_history(session_file).iter_text_lines()


def iter_codex_history_records(
    session_file: Union[str, Path, CodexHistory],
) -> Iterator[dict]:
    """Stream the parseable JSON dict records of a session's history.

    A paginated session's history spans several rollout files; the
    records of the whole chain are streamed in order (see
    :mod:`claude_code_tools.codex_history_chain`).

    Tolerant of malformed lines: invalid JSON, undecodable bytes,
    pathologically nested JSON, unparseable-but-valid JSON (e.g. an
    integer literal exceeding Python's digit limit, which raises a
    plain ``ValueError``), and non-dict records are skipped.
    Oversized-but-valid records (e.g. a huge tool result) are parsed
    normally, never dropped: only one line is materialized at a time,
    so peak memory is bounded by the largest single record.

    Args:
        session_file: A rollout file or resolved history.

    Yields:
        Each successfully parsed top-level dict record, in order.

    Raises:
        CodexHistoryChainError: If a paginated history is broken.
    """
    for raw_line in iter_codex_history_lines(session_file):
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            data = json.loads(raw_line)
        except (ValueError, RecursionError):
            # ValueError covers json.JSONDecodeError plus
            # non-decode failures like huge integer literals.
            continue
        if isinstance(data, dict):
            yield data


def _iter_bounded_lines(link: ChainLink) -> Iterator[bytes]:
    """Yield the raw lines of one link, stopping at its end offset."""
    with open(link.path, "rb") as f:
        if link.end_byte_offset is None:
            yield from f
            return
        remaining = link.end_byte_offset
        while remaining > 0:
            # The size limit keeps a huge record past the cut unread.
            raw = f.readline(remaining)
            if not raw:
                return
            remaining -= len(raw)
            yield raw


def _is_session_meta_line(raw: bytes) -> bool:
    """Whether a raw JSONL line is a ``session_meta`` record."""
    if _META_PROBE not in raw[:_META_PROBE_BYTES]:
        return False
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("type") == "session_meta"


def _first_line(path: Path) -> bytes:
    """Return a file's first raw line (empty when unreadable)."""
    try:
        with open(path, "rb") as f:
            return f.readline()
    except OSError:
        return b""


def _read_session_meta(path: Path) -> Optional[dict]:
    """Return the session_meta payload on a rollout's first line."""
    first = _first_line(path)
    try:
        data = json.loads(first)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("type") != "session_meta":
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


def _is_paginated_meta(meta: Optional[dict]) -> bool:
    """Whether a session_meta payload belongs to a paginated chain."""
    if meta is None:
        return False
    return (
        meta.get("history_mode") == "paginated"
        or meta.get("history_base") is not None
    )


def _history_base(
    path: Path, meta: Optional[dict] = None
) -> Optional[tuple[str, int]]:
    """Return ``(parent rollout id, end_byte_offset)`` of a rollout.

    Args:
        path: The rollout file.
        meta: Its session_meta payload, if already read.

    Raises:
        CodexHistoryChainError: If ``history_base`` is malformed.
    """
    if meta is None:
        meta = _read_session_meta(path)
    if meta is None:
        return None
    base = meta.get("history_base")
    if base is None:
        return None
    parent_id = base.get("thread_id") if isinstance(base, dict) else None
    offset = base.get("end_byte_offset") if isinstance(base, dict) else None
    if (
        not isinstance(parent_id, str)
        or not re.fullmatch(_UUID, parent_id)
        or not isinstance(offset, int)
        or isinstance(offset, bool)
        or offset < 0
    ):
        raise CodexHistoryChainError(
            f"Malformed history_base in {path}: {base!r}"
        )
    return parent_id.lower(), offset


def _check_offset(parent: Path, offset: int, child: Path) -> None:
    """Require an offset to end a whole line within the parent file.

    Raises:
        CodexHistoryChainError: If the offset is past the end of the
            parent or does not fall on a line boundary.
    """
    size = parent.stat().st_size
    if offset > size:
        raise CodexHistoryChainError(
            f"Codex session history is incomplete: {child} needs the "
            f"first {offset} bytes of {parent}, which has only {size}"
        )
    if offset == 0:
        return
    with open(parent, "rb") as f:
        f.seek(offset - 1)
        if f.read(1) != b"\n":
            raise CodexHistoryChainError(
                f"history_base in {child} ends mid-line in {parent} "
                f"(byte offset {offset})"
            )


def _absolute(path: Path) -> Path:
    """Return an absolute path with ``..`` removed (no symlink following)."""
    return Path(os.path.abspath(path))


def _search_roots(path: Path) -> list[tuple[Path, bool]]:
    """Return ``(directory, recursive)`` pairs that may hold siblings.

    For a file inside a Codex home (under ``sessions`` or
    ``archived_sessions``), both trees of that home, searched
    recursively; otherwise only the file's own directory, NOT
    recursively -- a copy in ``$HOME`` must never pull in (or let
    delete remove) the live rollouts deep below it.
    """
    absolute = _absolute(path)
    parents = absolute.parents
    # Codex's fixed layout: sessions/YYYY/MM/DD/<file> or
    # archived_sessions/<file>. Any other directory that merely has
    # such a name somewhere above it is not a Codex home.
    if len(parents) > 3 and parents[3].name == "sessions" and all(
        parents[i].name.isdigit() for i in range(3)
    ):
        home = parents[3].parent
    elif len(parents) > 1 and parents[0].name == "archived_sessions":
        home = parents[0].parent
    else:
        return [(absolute.parent, False)]
    return [(home / name, True) for name in _ROLLOUT_DIRS]


# Listing snapshots: {(root, recursive): {id: [files]}}, active only
# inside codex_listing_snapshot(). Outside one every lookup scans
# afresh, so safety checks (move, delete) always see the disk as it is.
_snapshot: Optional[
    dict[tuple[Path, bool], dict[str, list[tuple[Path, CodexRolloutName]]]]
] = None


@contextlib.contextmanager
def codex_listing_snapshot() -> Iterator[None]:
    """Reuse one directory listing for every chain lookup in a batch.

    Resolving thousands of sessions (indexing, listings, export-all)
    would otherwise rescan the rollout tree once per session. Inside
    this block each tree is listed once, on first use: the batch sees
    the files as of that moment, and a segment created later is seen
    by the next batch. Nested blocks share the outer snapshot.

    Yields:
        None.
    """
    global _snapshot
    if _snapshot is not None:
        yield
        return
    _snapshot = {}
    try:
        yield
    finally:
        _snapshot = None


def _listing(
    root: Path, recursive: bool
) -> dict[str, list[tuple[Path, CodexRolloutName]]]:
    """Map thread ids and rollout ids to the rollout files below root."""
    key = (root, recursive)
    if _snapshot is not None and key in _snapshot:
        return _snapshot[key]
    glob = root.rglob if recursive else root.glob
    by_id: dict[str, list[tuple[Path, CodexRolloutName]]] = {}
    try:
        candidates = sorted(glob("rollout-*.jsonl"))
    except OSError:
        candidates = []
    for candidate in candidates:
        parsed = parse_codex_rollout_name(candidate.name)
        if parsed is None:
            continue
        by_id.setdefault(parsed.thread_id, []).append((candidate, parsed))
        if parsed.thread_id != parsed.rollout_id:
            by_id.setdefault(parsed.rollout_id, []).append((candidate, parsed))
    if _snapshot is not None:
        _snapshot[key] = by_id
    return by_id


def _iter_rollouts(
    roots: Iterable[tuple[Path, bool]], some_id: str
) -> Iterator[tuple[Path, CodexRolloutName]]:
    """Yield rollout files in ``roots`` whose thread or rollout id is
    ``some_id``, root by root, in path order."""
    for root, recursive in roots:
        for candidate, parsed in _listing(root, recursive).get(some_id, []):
            if candidate.is_file():
                yield candidate, parsed


def _find_rollout(
    roots: Iterable[tuple[Path, bool]], rollout_id: str, *, require_unique: bool = False
) -> Optional[Path]:
    """Find the rollout file with a given rollout id, if any.

    A rollout id may belong to another thread (a paginated fork
    inherits its source thread's history).
    """
    matches = (
        path for path, name in _iter_rollouts(roots, rollout_id)
        if name.rollout_id == rollout_id
    )
    first = next(matches, None)
    if require_unique and (other := next(matches, None)) is not None:
        raise CodexHistoryChainError(
            f"Ambiguous ancestor rollout {rollout_id}: {first} and {other}"
        )
    return first


if __name__ == "__main__":
    # The Rust search UI consumes JSONL on stdout, including on Windows.
    import sys

    try:
        path = Path(sys.argv[1])
        if _read_session_meta(path) is None:
            sys.exit("unreadable Codex session header")
        for line in iter_codex_history_lines(path):
            sys.stdout.buffer.write(line.encode("utf-8"))
            if not line.endswith("\n"):
                sys.stdout.buffer.write(b"\n")
    except (OSError, CodexHistoryChainError) as exc:
        sys.exit(str(exc))
