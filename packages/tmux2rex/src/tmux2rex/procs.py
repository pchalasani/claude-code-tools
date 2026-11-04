"""Process table and tmux queries. Read-only: nothing here changes tmux."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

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
    """Every process on the machine: children, command line and parent."""

    kids: dict[int, list[int]]
    cmd: dict[int, str]
    parent: dict[int, int]

    @classmethod
    def read(cls) -> "ProcessTable":
        """Snapshot the process table with ``ps``."""
        out = run(["ps", "-ax", "-o", "pid=,ppid=,command="])
        kids: dict[int, list[int]] = {}
        cmd: dict[int, str] = {}
        parent: dict[int, int] = {}
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
                continue
            pid, ppid = int(parts[0]), int(parts[1])
            kids.setdefault(ppid, []).append(pid)
            parent[pid], cmd[pid] = ppid, parts[2]
        return cls(kids, cmd, parent)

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
