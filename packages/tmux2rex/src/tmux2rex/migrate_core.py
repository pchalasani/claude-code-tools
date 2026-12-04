"""What ``rex2herdr`` and ``rex2hc`` share: reading Rex, and the migration loop.

Both read a ``rexsnap`` snapshot (Rex is never changed) and rebuild its
sessions, tabs and panes in another multiplexer through a *target*, then
leave each agent's resume command waiting, quoted and unsubmitted, in its
pane. A target supplies the multiplexer-specific steps:

- ``existing()``: names already in use there;
- ``build(saved)``: create one session; returns a handle (None if nothing was
  built), a map from Rex block ids to its panes, and notes;
- ``queue(pane, block, cmd)``: leave a command at a pane's prompt; returns a
  note when it could not;
- ``finish(handle, label)``: give the finished session its real name.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

from tmux2rex.build import Rex
from tmux2rex.config import load
from tmux2rex.rexsnap import _floating, _named, _tiled, leaves, save

CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class Target(Protocol):
    """A multiplexer that sessions are rebuilt in."""

    plan: bool
    printed: list[str]

    def existing(self) -> set[str]: ...
    def build(self, saved: dict) -> tuple[object | None, dict[str, str], list[str]]: ...
    def queue(self, pane: str, block: dict, cmd: str) -> str | None: ...
    def finish(self, handle: object, label: str) -> None: ...


def building(label: str, tool: str) -> str:
    """The temporary name of a session while it is being built."""
    return f"{label} ({tool}: incomplete)"


def tab_panes(window: dict) -> tuple[dict, list[str], list[str]]:
    """A saved Rex tab's tiled tree, its tiled blocks in order, and the
    floating blocks to add as extra splits (a tab of only floating panes
    keeps its first one as the tab's pane)."""
    tree = _tiled(window)
    order = leaves(tree)
    floats = _floating(window)
    if not order and floats:
        order, floats = floats[:1], floats[1:]
    return tree, order, floats


def label_of(item: dict | None) -> str | None:
    """A label someone chose (not one Rex made up), safe to pass as an
    argument: one starting with "-" would be read as an option."""
    label = (item or {}).get("label")
    return label if _named(label) and not label.startswith("-") else None


def exact_ratios(node: dict, out: dict | None = None) -> dict[tuple[str, str], float]:
    """Each split's exact ratio, keyed by (first block before, first after)."""
    out = {} if out is None else out
    if "split" in node:
        s = node["split"]
        before, after = leaves(s["before"]), leaves(s["after"])
        if before and after:
            out[(before[0], after[0])] = float(s.get("ratio", 0.5))
        exact_ratios(s["before"], out)
        exact_ratios(s["after"], out)
    return out


def leaf_rects(node: dict, out: dict | None = None) -> dict[str, list[float]]:
    """Each tiled block's rectangle ``[x, y, w, h]`` (fractions of the tab)."""
    out = {} if out is None else out
    if "split" in node:
        leaf_rects(node["split"]["before"], out)
        leaf_rects(node["split"]["after"], out)
    elif node.get("block_id") and node.get("rect"):
        out[node["block_id"]] = [float(v) for v in node["rect"]]
    return out


def take_snapshot(
    server: str | None, rex_bin: str, config: str | None, ssh: str | None = None
) -> dict:
    """A fresh snapshot of a Rex server, written nowhere permanent.

    Args:
        server: Rex server on this machine (``rex -S``), else the default.
        rex_bin: The rex executable.
        config: tmux2rex config file (agent accounts).
        ssh: Take it on this SSH host instead, with that machine's rexsnap.

    Raises:
        RuntimeError: If the server is not on the machine that runs the save
            (agents are found from that machine's processes), or it fails.
    """
    if ssh:
        if server:
            raise RuntimeError("--server can't be combined with --machine: "
                               "the snapshot is of that machine's default Rex server")
        remote = "export PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH; rexsnap save --stdout"
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", ssh, remote],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"rexsnap on {ssh}: {r.stderr.strip() or r.stdout.strip()}")
        return json.loads(r.stdout)
    target = server or os.environ.get("REX_SERVER")
    if target and not target.startswith("unix://"):
        raise RuntimeError(
            "agents are found from this machine's processes: take the snapshot "
            "on the machine whose Rex server holds the sessions"
        )
    rex = Rex(server=server, rex=rex_bin, autostart=False)
    # A scratch file: never adds to (or prunes) rexsnap's history.
    with tempfile.TemporaryDirectory() as tmp:
        _, snap = save(rex, load(config), Path(tmp) / "snap.json")
    return snap


def queue_text(cmd: str) -> str | None:
    """``cmd`` as one inert, single-quoted shell word, or None when it holds
    control characters (inside a terminal they act as keys, even quoted)."""
    from tmux2rex.build import quote

    return None if CONTROL.search(cmd) else quote(cmd)


def migrate(
    t: Target, snap: dict, tool: str, only: list[str] | None = None,
    queue: bool = True,
) -> dict:
    """Rebuild a snapshot's Rex sessions through a target.

    Args:
        t: The target (or a planner).
        snap: A ``rexsnap`` snapshot.
        tool: The tool's name, for temporary session names.
        only: Rebuild only these session labels; all when empty.
        queue: Leave each pane's command, quoted, at its prompt.

    Returns:
        ``{"ran": True, "built", "skipped", "queued", "notes"}``.
    """
    built, skipped, queued, notes = [], [], [], []
    try:
        existing = t.existing()
    except (RuntimeError, ValueError, OSError):
        if not t.plan:
            raise
        existing = set()  # a plan needs no server; it can't see what exists
        notes.append("no server answered; existing sessions not checked")
    for saved in snap["sessions"]:
        label = saved["label"]
        if only and label not in only:
            continue
        why = None
        if label in existing:
            why = "that name is already in use"
        elif label.startswith("-"):
            why = "a name starting with - would be read as an option"
        elif building(label, tool) in existing:
            why = "an incomplete earlier build is still there; close it and run again"
        if why:
            skipped.append({"session": label, "why": why})
            continue
        handle, mapping, more = t.build(saved)
        notes += [f"{label}: {n}" for n in more]
        if handle is None:
            skipped.append({"session": label, "why": "it has no tabs"})
            continue
        for b in saved["blocks"]:
            cmd, pane = b.get("command"), mapping.get(b["block_id"])
            if not queue or not cmd or not pane:
                continue
            note = t.queue(pane, b, cmd)
            if note:
                notes.append(f"{b['key']}: {note}")
                continue
            queued.append({"pane": b["key"], "target_pane": pane, "command": cmd,
                           "exact": bool(b.get("exact"))})
        # Only now does it take the session's name: a run that stopped
        # halfway leaves the temporary name, and a retry says so.
        t.finish(handle, label)
        built.append(label)
    return {"ran": True, "built": built, "skipped": skipped, "queued": queued,
            "notes": notes}


def plan_line(cmd: list[str]) -> str:
    """A command line as it would be typed."""
    return " ".join(shlex.quote(a) for a in cmd)
