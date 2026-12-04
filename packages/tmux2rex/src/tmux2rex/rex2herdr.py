"""``rex2herdr``: recreate Rex sessions in herdr, passively.

Reads a ``rexsnap`` snapshot of this machine's Rex server (taken fresh, or a
saved one) and rebuilds it in a running herdr server: every Rex session
becomes a herdr workspace with the same label, every Rex tab a herdr tab,
and every pane a herdr pane in the same place, size and folder. Nothing is
launched: where an agent or program was running, its resume command is typed
at the prompt inside single quotes and never submitted, so pressing Enter by
mistake only gets "command not found". Rex is only read, never changed.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from pathlib import Path

from tmux2rex.build import quote
from tmux2rex.rexsnap import _floating, _named, _tiled, leaves, split_plan


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class Herdr:
    """Runs (or, with ``plan``, prints) herdr CLI commands.

    Args:
        plan: Print the commands instead of running them.
        session: herdr session to target (``herdr --session``), else the
            default one.
        herdr: Path of the herdr executable.
    """

    def __init__(
        self, plan: bool = False, session: str | None = None, herdr: str = "herdr"
    ) -> None:
        self.plan, self.session, self.herdr = plan, session, herdr
        self.printed: list[str] = []
        self.fake = 0

    def argv(self, *args: str) -> list[str]:
        """Full command line for ``herdr ARGS``."""
        return [self.herdr, *(["--session", self.session] if self.session else []), *args]

    def __call__(self, *args: str) -> dict:
        """Run ``herdr ARGS`` and return its JSON ``result`` (``{}`` if none).

        Raises:
            RuntimeError: If herdr fails.
        """
        cmd = self.argv(*args)
        if self.plan:
            self.printed.append(" ".join(shlex.quote(a) for a in cmd))
            self.fake += 1
            n = self.fake
            pane = {"pane_id": f"planned:p{n}"}
            return {
                "workspace": {"workspace_id": f"planned:w{n}"},
                "tab": {"tab_id": f"planned:t{n}"},
                "root_pane": pane,
                "pane": pane,
            }
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        except FileNotFoundError as e:
            raise RuntimeError(f"herdr not found ({self.herdr}): install it first") from e
        if r.returncode:
            raise RuntimeError(f"{' '.join(cmd[1:4])}…: {r.stderr.strip()}")
        try:
            return json.loads(r.stdout).get("result") or {}
        except ValueError:
            return {}

    def read(self, *args: str) -> dict:
        """Run a read-only herdr command even in plan mode."""
        try:
            r = subprocess.run(self.argv(*args), capture_output=True, text=True)
        except FileNotFoundError as e:
            raise RuntimeError(f"herdr not found ({self.herdr}): install it first") from e
        if r.returncode:
            raise RuntimeError(f"herdr {' '.join(args[:2])}: {r.stderr.strip()}")
        return json.loads(r.stdout).get("result") or {}


def workspace_labels(h: Herdr) -> set[str]:
    """Labels of the workspaces already in the herdr session.

    Raises:
        RuntimeError: If no herdr server answers.
    """
    res = h.read("workspace", "list")
    return {w.get("label") for w in res.get("workspaces", [])}


def idle_shell(h: Herdr, pane: str) -> bool:
    """True if the pane's foreground process is its own shell."""
    try:
        info = h.read("pane", "process-info", "--pane", pane)["process_info"]
    except (RuntimeError, KeyError, ValueError):
        return False
    fg = info.get("foreground_processes") or []
    return bool(fg) and all(p.get("pid") == info.get("shell_pid") for p in fg)


def wait_ready(h: Herdr, pane: str, timeout: float = 20.0) -> bool:
    """Wait until a new pane's shell is idle and its screen has settled."""
    end, last, calm = time.time() + timeout, None, 0
    while time.time() < end:
        r = subprocess.run(
            h.argv("pane", "read", pane, "--source", "visible"),
            capture_output=True,
            text=True,
        )
        # Digits blanked, so a prompt's ticking clock still counts as settled.
        text = re.sub(r"\d", "0", r.stdout) if r.returncode == 0 else None
        if text and text.strip() and text == last and idle_shell(h, pane):
            calm += 1
            if calm >= 3:
                return True
        else:
            calm = 0
        last = text
        time.sleep(0.35)
    return False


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


def build_session(
    h: Herdr, saved: dict
) -> tuple[str | None, dict[str, str], list[str]]:
    """Create one herdr workspace mirroring a saved Rex session.

    Returns:
        The new workspace id (None if the session had no tabs), a map from
        Rex block ids to herdr pane ids, and notes about what could not be
        carried over. The workspace keeps its temporary name: ``migrate``
        renames it once its commands are typed.
    """
    by_id = {b["block_id"]: b for b in saved["blocks"]}

    def cwd(bid: str) -> list[str]:
        path = by_id.get(bid, {}).get("pane_current_path")
        if path and not h.plan and not Path(path).is_dir():
            notes.append(f"folder {path} is gone; pane {bid[-12:]} opens in herdr's default")
            return []
        return ["--cwd", path] if path else []

    ws, mapping, notes = None, {}, []
    for w in saved["windows"]:
        tree = _tiled(w)
        order = leaves(tree)
        floats = _floating(w)
        if not order and floats:
            order = floats[:1]  # a tab of only floating panes keeps one
            floats = floats[1:]
        notes += [f"floating pane {b[-12:]} became a split" for b in floats]
        if not order:
            continue
        first = order[0]
        label = w.get("label") if _named(w.get("label")) else None
        if label and label.startswith("-"):
            label = None  # herdr would read it as an option
        if ws is None:
            # Built under a temporary name, renamed when complete, so a
            # failed build is never mistaken for a finished one on a retry.
            res = h(
                "workspace", "create", *cwd(first),
                "--label", building(saved["label"]), "--no-focus",
            )
            ws = res["workspace"]["workspace_id"]
            if label:
                h("tab", "rename", res["tab"]["tab_id"], label)
        else:
            res = h(
                "tab", "create", "--workspace", ws, *cwd(first),
                *(["--label", label] if label else []), "--no-focus",
            )
        mapping[first] = res["root_pane"]["pane_id"]
        # Rex's ratio is the share of the first (left or top) part, which
        # is the part that keeps the anchor; herdr's --ratio is the same.
        ratios = exact_ratios(tree)
        for anchor, new, side, pct in split_plan(tree):
            ratio = min(0.99, max(0.01, ratios.get((anchor, new), 1 - pct / 100)))
            res = h(
                "pane", "split", mapping[anchor], *cwd(new),
                "--direction", "right" if side == "right" else "down",
                "--ratio", repr(ratio), "--no-focus",
            )
            mapping[new] = res["pane"]["pane_id"]
        for b in floats:
            res = h(
                "pane", "split", mapping[order[-1]], *cwd(b),
                "--direction", "down", "--no-focus",
            )
            mapping[b] = res["pane"]["pane_id"]
        for old in order + floats:
            # A label starting with "-" would be read as a herdr option.
            if _named(by_id.get(old, {}).get("label")) and not by_id[old]["label"].startswith("-"):
                h("pane", "rename", mapping[old], by_id[old]["label"])
    return ws, mapping, notes


def building(label: str) -> str:
    """The temporary name of a workspace while it is being built."""
    return f"{label} (rex2herdr: incomplete)"


def migrate(
    h: Herdr, snap: dict, only: list[str] | None = None, queue: bool = True
) -> dict:
    """Rebuild a snapshot's Rex sessions in herdr.

    Args:
        h: The herdr server (or a planner).
        snap: A ``rexsnap`` snapshot.
        only: Rebuild only these session labels; all when empty.
        queue: Type each pane's command, quoted, at its prompt.

    Returns:
        ``{"ran": True, "built", "skipped", "queued", "notes"}``.
    """
    built, skipped, queued, notes = [], [], [], []
    try:
        existing = workspace_labels(h)
    except (RuntimeError, ValueError):
        if not h.plan:
            raise
        existing = set()  # a plan needs no herdr; it can't see what exists
        notes.append("no herdr server answered; existing workspaces not checked")
    for saved in snap["sessions"]:
        if only and saved["label"] not in only:
            continue
        if saved["label"] in existing:
            skipped.append({"session": saved["label"], "why": "a workspace has that name"})
            continue
        if saved["label"].startswith("-"):
            skipped.append({"session": saved["label"],
                            "why": "herdr would read a name starting with - as an option"})
            continue
        if building(saved["label"]) in existing:
            skipped.append({"session": saved["label"],
                            "why": "an incomplete earlier build is still there; "
                            "close that workspace and run again"})
            continue
        ws, mapping, more = build_session(h, saved)
        notes += [f"{saved['label']}: {n}" for n in more]
        if ws is None:
            skipped.append({"session": saved["label"], "why": "it has no tabs"})
            continue
        for b in saved["blocks"]:
            cmd = b.get("command")
            pane = mapping.get(b["block_id"])
            if not cmd or not pane:
                continue
            if not queue:
                continue
            if _CONTROL.search(cmd):
                # Inside a terminal these act as keys (Return, Ctrl-U) even
                # within quotes.
                notes.append(f"{b['key']}: command has control characters; not typed")
                continue
            # Comments too go in quotes: zsh treats a typed # as a command
            # unless interactive_comments is set.
            if not h.plan and not wait_ready(h, pane):
                notes.append(f"{b['key']}: shell not ready; command not typed")
                continue
            h("pane", "send-text", pane, quote(cmd))
            queued.append({"pane": b["key"], "herdr_pane": pane, "command": cmd,
                           "exact": bool(b.get("exact"))})
        # Only now does it take the session's name: a run that stopped
        # halfway leaves the temporary name, and a retry says so.
        h("workspace", "rename", ws, saved["label"])
        built.append(saved["label"])
    return {"ran": True, "built": built, "skipped": skipped, "queued": queued,
            "notes": notes}
