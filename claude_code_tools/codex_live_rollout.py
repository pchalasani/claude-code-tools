"""Identify the rollout held open by a native Codex thread writer."""

import os
import struct
import subprocess
import sys
from pathlib import Path


def _locked(path: Path) -> bool:
    """Check an existing native advisory lock without creating a lock file."""
    try:
        with path.open("rb") as lock:
            if sys.platform == "win32":
                import msvcrt

                # Codex locks the entire file, including byte zero of an
                # empty lock file. Probe only that byte on our read handle.
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except PermissionError as exc:
                    raise ValueError(
                        "Active Codex writer on Windows: close the Codex session, "
                        "then port again."
                    ) from exc
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                return False
            import fcntl

            if sys.platform == "darwin":
                # Darwin F_GETLK reports a conflicting flock without taking
                # a transient shared lock that could deny a new Codex writer.
                flock = struct.Struct("qqihh")  # Darwin struct flock
                probe = flock.pack(0, 0, 0, fcntl.F_RDLCK, os.SEEK_SET)
                result = fcntl.fcntl(lock, fcntl.F_GETLK, probe)
                return flock.unpack(result)[3] != fcntl.F_UNLCK
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        return False
    except (ImportError, OSError) as exc:
        raise ValueError(f"Cannot check native writer lock {path}: {exc}") from exc
    return False


def _lsof(*args: str) -> bytes:
    """Run a file- or PID-scoped descriptor query, failing closed on errors."""
    try:
        return subprocess.run(
            ["lsof", "-nP", *args],
            capture_output=True,
            timeout=15,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cannot inspect the active Codex writer: {exc}") from exc


def live_rollout_path(home: Path, thread_id: str) -> Path | None:
    """Find the writable rollout of a locked thread, or None for an idle thread."""
    from claude_code_tools.codex_history_chain import (
        _read_session_meta,
        parse_codex_rollout_name,
    )

    lock = home / "thread-writer-locks" / f"{thread_id.lower()}.lock"
    if not _locked(lock):
        return None
    # An open lock descriptor need not own the lock. With multiple holders we
    # cannot identify the owner portably (Darwin hides flock ownership).
    holders = set(_lsof("-t", "--", str(lock.absolute())).splitlines())
    if len(holders) != 1 or not next(iter(holders)).isdigit():
        raise ValueError(f"Cannot identify the active Codex writer for {thread_id}")
    pid = holders.pop().decode("ascii")
    roots = [home.absolute() / d for d in ("sessions", "archived_sessions")]
    resolved_roots = [(root.resolve(), root) for root in roots]
    matches = set()
    lock_path = lock.resolve()
    saw_lock = False
    # NUL-terminated fields preserve whitespace in filenames. The p record
    # starts the listing, then each f record describes one descriptor.
    for record in _lsof("-p", pid, "-F0afDin").split(b"\0\n"):
        if not record.startswith(b"f"):
            continue
        fields = {item[:1]: item[1:] for item in record.split(b"\0")}
        name = Path(os.fsdecode(fields.get(b"n", b"")))
        if not name.is_absolute():
            continue
        if name == lock_path:
            saw_lock = True
        if fields.get(b"a") not in (b"w", b"u"):
            continue
        if not parse_codex_rollout_name(name.name):
            continue
        for physical, logical in resolved_roots:
            if not name.is_relative_to(physical):
                continue
            path = logical / name.relative_to(physical)
            try:
                st = path.stat()
                identity = (int(fields[b"D"], 16), int(fields[b"i"]))
                if (st.st_dev, st.st_ino) != identity:
                    raise ValueError("descriptor no longer identifies the file")
                meta = _read_session_meta(path) or {}
                owner = meta.get("id") or meta.get("session_id")
                if not isinstance(owner, str) or not owner:
                    raise ValueError("missing thread id")
            except (OSError, KeyError, ValueError) as exc:
                raise ValueError(
                    f"Cannot identify writable rollout {path}: {exc}"
                ) from exc
            if owner.lower() == thread_id.lower():
                matches.add(path)
            break
    if not saw_lock or len(matches) != 1:
        raise ValueError(
            f"Cannot select the active rollout for {thread_id}: "
            f"writer lock observed={saw_lock}, "
            f"matching writable rollouts={len(matches)}"
        )
    return matches.pop()
