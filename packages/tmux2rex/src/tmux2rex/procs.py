"""Process table and tmux queries. Read-only: nothing here changes tmux."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SEP = "\x1f"
PANE_FIELDS = [
    "session_name",
    "window_index",
    "window_name",
    "pane_index",
    "pane_id",
    "pane_pid",
    "pane_current_command",
    "pane_current_path",
    "pane_width",
    "pane_height",
    "window_layout",
    "pane_active",
    "window_active",
    "pane_title",  # last: Codex sets it to "<thread name> | <folder>"
]
_ANSI = re.compile(r"\x1b\[[0-9;:?]*[A-Za-z]")


def run(cmd: list[str]) -> str:
    """Run a command and return its stdout.

    Raises:
        subprocess.CalledProcessError: If the command exits non-zero.
        FileNotFoundError: If the program does not exist.
    """
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


@dataclass
class ProcessTable:
    """Every process on the machine: children, command line, parent, and the
    process group / terminal foreground group (empty when unknown)."""

    kids: dict[int, list[int]]
    cmd: dict[int, str]
    parent: dict[int, int]
    pgid: dict[int, int] = field(default_factory=dict)
    tpgid: dict[int, int] = field(default_factory=dict)

    @classmethod
    def read(cls) -> "ProcessTable":
        """Snapshot the process table with ``ps``."""
        out = run(["ps", "-ax", "-o", "pid=,ppid=,pgid=,tpgid=,command="])
        kids: dict[int, list[int]] = {}
        cmd: dict[int, str] = {}
        parent: dict[int, int] = {}
        pgid: dict[int, int] = {}
        tpgid: dict[int, int] = {}
        for line in out.splitlines():
            parts = line.split(None, 4)
            if len(parts) < 5 or not all(x.lstrip("-").isdigit() for x in parts[:4]):
                continue
            pid, ppid = int(parts[0]), int(parts[1])
            kids.setdefault(ppid, []).append(pid)
            parent[pid], cmd[pid] = ppid, parts[4]
            pgid[pid], tpgid[pid] = int(parts[2]), int(parts[3])
        return cls(kids, cmd, parent, pgid, tpgid)

    def descendants(self, pid: int) -> list[int]:
        """``pid``'s descendants, depth-first."""
        out: list[int] = []
        stack = list(reversed(self.kids.get(pid, [])))
        while stack:
            k = stack.pop()
            out.append(k)
            stack.extend(reversed(self.kids.get(k, [])))
        return out

    def depth(self, pid: int, root: int) -> int:
        """Parent hops from ``pid`` up to ``root``."""
        n = 0
        while pid != root and pid in self.parent and n < 1000:
            pid, n = self.parent[pid], n + 1
        return n


def list_panes() -> list[dict[str, str]]:
    """One dict per tmux pane on the default tmux server.

    Raises:
        RuntimeError: If tmux is not installed or no server is running.
    """
    fmt = SEP.join("#{%s}" % f for f in PANE_FIELDS)
    try:
        out = run(["tmux", "list-panes", "-a", "-F", fmt])
    except FileNotFoundError as e:
        raise RuntimeError("tmux is not installed") from e
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"no tmux server answering: {e.stderr.strip()}") from e
    return [dict(zip(PANE_FIELDS, line.split(SEP))) for line in out.splitlines()]


def capture_screen(pane_id: str) -> list[str]:
    """The rows a pane shows now, as drawn (no scrollback, no joining)."""
    try:
        return run(["tmux", "capture-pane", "-p", "-t", pane_id]).split("\n")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def capture(pane_id: str, colors: bool) -> str:
    """A pane's whole scrollback, soft-wrapped lines joined."""
    args = ["tmux", "capture-pane", "-p", "-J", "-S", "-", "-t", pane_id]
    if colors:
        args.insert(3, "-e")
    return run(args)


def strip_ansi(text: str) -> str:
    """Text without SGR and other CSI escape sequences."""
    return _ANSI.sub("", text)


def tail(text: str, n: int) -> list[str]:
    """Last ``n`` lines, ignoring trailing blank ones."""
    lines = text.rstrip("\n").splitlines()
    while lines and not strip_ansi(lines[-1]).strip():
        lines.pop()
    return lines[-n:] if n else []


def exact_argv(pid: int) -> list[str] | None:
    """A process's arguments exactly as passed, or None if unreadable.

    ``ps`` joins arguments with spaces, losing their quoting, so a command
    rebuilt from it can mean something else. Linux exposes the real argv
    in /proc; macOS through the KERN_PROCARGS2 sysctl.
    """
    proc = Path(f"/proc/{pid}/cmdline")
    if proc.exists():
        try:
            raw = proc.read_bytes()
        except OSError:
            return None
        args = raw.split(b"\0")
        if args and args[-1] == b"":
            args.pop()
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return None
        return _plausible([a.decode(errors="surrogateescape") for a in args], exe)
    if sys.platform != "darwin":
        return None
    return _darwin_argv(pid)


def _darwin_argv(pid: int) -> list[str] | None:
    import ctypes
    import ctypes.util
    import struct

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)

    def sysctl(mib: list[int], size: int) -> bytes | None:
        arr = (ctypes.c_int * len(mib))(*mib)
        buf = ctypes.create_string_buffer(size)
        sz = ctypes.c_size_t(size)
        if libc.sysctl(arr, len(mib), buf, ctypes.byref(sz), None, 0) != 0:
            return None
        return buf.raw[: sz.value]

    argmax = sysctl([1, 8], 4)  # CTL_KERN, KERN_ARGMAX
    if not argmax:
        return None
    raw = sysctl([1, 49, pid], struct.unpack("i", argmax)[0])  # KERN_PROCARGS2
    if not raw or len(raw) < 4:
        return None
    argc = struct.unpack("i", raw[:4])[0]
    rest = raw[4:]
    end = rest.find(b"\0")  # the executable path, then NUL padding
    if end < 0:
        return None
    exe = rest[:end].decode(errors="surrogateescape")
    args = rest[end:].lstrip(b"\0").split(b"\0")[:argc]
    if len(args) != argc:
        return None
    return _plausible([a.decode(errors="surrogateescape") for a in args], exe)


def _plausible(argv: list[str], exe: str | None = None) -> list[str] | None:
    """``argv``, unless rerunning it would not start the same program.

    Rejected: a rewritten title (npm shows ``npm run dev``: a first element
    holding spaces, empty strings where arguments were), and an ``argv[0]``
    that does not resolve to the executable actually running (``exec -a``,
    or a name the PATH would map elsewhere).
    """
    if not argv or " " in argv[0] or (len(argv) > 1 and argv[-1] == ""):
        return None
    if exe is not None:
        found = shutil.which(argv[0]) if "/" not in argv[0] else argv[0]
        try:
            if not found or os.path.realpath(found) != os.path.realpath(exe):
                return None
        except OSError:
            return None
    return argv


def working_dirs(pids: list[int]) -> dict[int, str]:
    """The current folder of each process that can be read."""
    if not pids:
        return {}
    if Path("/proc/self/cwd").exists():
        out = {}
        for pid in pids:
            try:
                out[pid] = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                pass
        return out
    # lsof exits 1 when any process is gone; what it printed still counts.
    r = subprocess.run(
        ["lsof", "-a", "-p", ",".join(map(str, pids)), "-d", "cwd", "-Fpn"],
        capture_output=True,
        text=True,
    )
    found: dict[int, str] = {}
    pid = 0
    for line in r.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n"):
            found[pid] = line[1:]
    return found


def on_terminal(pid: int) -> bool | None:
    """True if stdin, stdout and stderr are all a terminal; None if unknown.

    A process fed by a pipe (even one whose writer already exited), or with
    its output redirected to a file, cannot be restarted from its argv
    alone: the redirection is part of the shell, not of the process.
    """
    fds = Path(f"/proc/{pid}/fd")
    if fds.is_dir():
        try:
            return all(
                os.readlink(fds / str(n)).startswith(("/dev/pts/", "/dev/tty"))
                for n in (0, 1, 2)
            )
        except OSError:
            return None
    try:
        out = run(["lsof", "-a", "-p", str(pid), "-d", "0,1,2", "-Fn"])
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    names = [x[1:] for x in out.splitlines() if x.startswith("n")]
    return len(names) == 3 and all(n.startswith("/dev/tty") for n in names)
