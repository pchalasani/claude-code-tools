"""``rex2herdr``: recreate Rex sessions in the herdr terminal app, passively.

Every Rex session becomes a herdr workspace with the same label, every Rex
tab a herdr tab, and every pane a herdr pane in the same place, size and
folder. Where an agent or program was running, its resume command is typed
at the prompt inside single quotes and never submitted. The shared steps
(reading Rex, the loop, quoting) live in ``migrate_core``.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from tmux2rex import migrate_core as core
from tmux2rex.migrate_core import exact_ratios, label_of, tab_panes
from tmux2rex.rexsnap import split_plan

TOOL = "rex2herdr"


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
            self.printed.append(core.plan_line(cmd))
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

    # -- the migration target ---------------------------------------------

    def existing(self) -> set[str]:
        """Labels of the workspaces already in the herdr session."""
        return {w.get("label") for w in self.read("workspace", "list").get("workspaces", [])}

    def build(self, saved: dict) -> tuple[str | None, dict[str, str], list[str]]:
        """Create one herdr workspace mirroring a saved Rex session."""
        return build_session(self, saved)

    def queue(self, pane: str, block: dict, cmd: str) -> str | None:
        """Type ``cmd``, quoted, at the pane's prompt."""
        text = core.queue_text(cmd)
        if text is None:
            return "command has control characters; not typed"
        if not self.plan and not wait_ready(self, pane):
            return "shell not ready; command not typed"
        self("pane", "send-text", pane, text)
        return None

    def finish(self, handle: object, label: str) -> None:
        """Give the finished workspace its real name."""
        self("workspace", "rename", str(handle), label)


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


def build_session(
    h: Herdr, saved: dict
) -> tuple[str | None, dict[str, str], list[str]]:
    """Create one herdr workspace mirroring a saved Rex session.

    Returns:
        The new workspace id (None if the session had no tabs), a map from
        Rex block ids to herdr pane ids, and notes about what could not be
        carried over. The workspace keeps its temporary name until
        ``finish``.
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
        tree, order, floats = tab_panes(w)
        notes += [f"floating pane {b[-12:]} became a split" for b in floats]
        if not order:
            continue
        first, label = order[0], label_of(w)
        if ws is None:
            res = h(
                "workspace", "create", *cwd(first),
                "--label", core.building(saved["label"], TOOL), "--no-focus",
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
            if label_of(by_id.get(old)):
                h("pane", "rename", mapping[old], by_id[old]["label"])
    return ws, mapping, notes


def migrate(h: Herdr, snap: dict, only: list[str] | None = None, queue: bool = True) -> dict:
    """Rebuild a snapshot's Rex sessions in herdr (see ``migrate_core.migrate``)."""
    return core.migrate(h, snap, TOOL, only, queue)
