"""Command line: ``rexsnap save | restore | list``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tmux2rex import __version__, snappick
from tmux2rex.build import Rex
from tmux2rex.config import load
from tmux2rex.rexsnap import latest, restore, save

EPILOG = """\
typical use:
  rexsnap save                 # before restarting the Rex server (read-only)
  rexsnap restore              # after it: pick a snapshot, check, resume
  rexsnap restore --dry-run    # what would be resumed where
  rexsnap restore --queue      # or: leave each command, quoted, in its pane
  rexsnap list                 # numbered snapshots; rexsnap restore 3 picks one

Snapshots live in ~/.local/state/rexsnap/. A plain restore uses the newest
one from before the server last started (marked * in the list).
Settings (agent accounts): ~/.config/tmux2rex/config.toml.
"""


def _summary(snap: dict) -> list[str]:
    lines = []
    for s in snap["sessions"]:
        cmds = [b for b in s["blocks"] if b.get("command")]
        lines.append(
            f"  {s['label']}: {len(s['blocks'])} panes, "
            f"{sum(1 for b in cmds if b.get('exact'))} to resume"
            + (
                f", {sum(1 for b in cmds if not b.get('exact'))} by hand"
                if any(not b.get("exact") for b in cmds)
                else ""
            )
        )
    return lines


def cmd_save(a: argparse.Namespace, rex: Rex) -> int:
    if a.stdout:
        # Only the snapshot, on stdout (for rex2hc over ssh); no file kept.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            _, snap = save(rex, load(a.config), Path(tmp) / "snap.json")
        print(json.dumps(snap))
        return 0
    path, snap = save(rex, load(a.config), Path(a.out) if a.out else None)
    if a.json:
        print(json.dumps({"ran": True, "ok": True, "snapshot": str(path)}, indent=1))
    else:
        print(f"saved {path}")
        print("\n".join(_summary(snap)))
    return 0


def _interactive(a: argparse.Namespace) -> bool:
    return not a.json and not a.yes and sys.stdin.isatty() and sys.stdout.isatty()


def cmd_restore(a: argparse.Namespace, rex: Rex) -> int:
    ask = _interactive(a)
    if a.snapshot:
        path = snappick.resolve(rex, a.snapshot)
    elif ask:
        chosen = snappick.choose(rex, sys.stdin, sys.stdout)
        if chosen is None:
            return 0
        path = chosen
    else:
        path = latest(rex)
    snap = json.loads(path.read_text())
    only = [s for s in (a.sessions or "").split(",") if s]
    prompt = "" if a.no_prompt else a.prompt
    cfg = load(a.config)
    if ask and not a.dry_run:
        # Show what would happen, and type nothing until the user agrees.
        plan = restore(rex, snap, cfg, only, True, a.queue, prompt)
        _report(plan, path, snap, True, a.queue)
        if not plan["started"] and not plan["rebuilt"]:
            return 0
        sys.stdout.write("go ahead? [y/N] ")
        sys.stdout.flush()
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            return 0
        # Only what the user saw: a pane that became idle meanwhile waits.
        approved = {x["pane"] for x in plan["started"]}
    else:
        approved = None
    res = restore(rex, snap, cfg, only, a.dry_run, a.queue, prompt, approved)
    res["snapshot"] = str(path)
    if a.json:
        print(json.dumps(res, indent=1))
        return 0
    _report(res, path, snap, a.dry_run, a.queue)
    return 0


def _report(res: dict, path: Path, snap: dict, dry_run: bool, queue: bool) -> None:
    verb = "would " if dry_run else ""
    verb += "queue" if queue else "resume"
    verb += "" if dry_run else "d"
    print(f"snapshot {path} ({snap['created']})")
    if res["prompt"]:
        print(f"first message for each resumed agent: {res['prompt']}")
    for s in res["rebuilt"]:
        print(f"  {'would rebuild' if dry_run else 'rebuilt'} session {s}")
    for x in res["started"]:
        print(f"  {verb} {x['pane']}: {x['command']}")
    for x in res["skipped"]:
        print(f"  SKIPPED {x['pane']}: {x['why']}\n      {x['command']}")
    for n in res["notes"]:
        print(f"  note: {n}")


def cmd_list(a: argparse.Namespace, rex: Rex) -> int:
    found = list(enumerate(snappick.entries(rex), 1))[: a.n]
    if a.json:
        rows = [
            {"n": i, "snapshot": str(e.path), "saves": len(e.paths), "first": e.first,
             "last": e.last, "sessions": e.sessions, "agents": e.agents,
             "resumable": e.resumable, "by_hand": e.by_hand,
             "before_restart": e.before_restart, "default": e.default}
            for i, e in found
        ]
        print(json.dumps({"ran": True, "snapshots": rows}, indent=1))
        return 0
    print("\n".join(snappick.table(found)))
    print("* = what a plain rexsnap restore uses; rexsnap restore N picks entry N")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rexsnap",
        description="Save which agent runs in each Rex pane, and resume them "
        "after a Rex server restart or crash.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--server", help="Rex server (rex -S); default: the local one")
    ap.add_argument("--rex", default="rex", help="rex executable")
    ap.add_argument("--config", help="tmux2rex config file")
    ap.add_argument("--json", action="store_true", help="JSON output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("save", help="record layouts and agents (read-only)")
    p.add_argument("--out", help="snapshot file (default: a new one in the state dir)")
    p.add_argument("--stdout", action="store_true",
                   help="print the snapshot as JSON instead; keep no file")
    p = sub.add_parser("restore", help="resume saved agents in their panes")
    p.add_argument(
        "snapshot",
        nargs="?",
        help="a number from rexsnap list, part of a file name (1221-1857), or a "
        "path; in a terminal, left out, a menu offers the newest ones",
    )
    p.add_argument("--sessions", help="only these session labels (comma-separated)")
    p.add_argument(
        "-y", "--yes", action="store_true",
        help="no menu and no question: the default snapshot, at once",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="change nothing")
    mode.add_argument(
        "--queue",
        action="store_true",
        help="type each command in quotes at its pane's prompt, not run; "
        "a later plain restore runs them",
    )
    first = p.add_mutually_exclusive_group()
    first.add_argument(
        "--prompt",
        help="first message for each resumed Claude Code / Codex / Pi session "
        "(default: restore_prompt in the config, else one asking it to "
        "restart its background work)",
    )
    first.add_argument(
        "--no-prompt", action="store_true", help="resume agents with no message"
    )
    p = sub.add_parser("list", help="list snapshots")
    p.add_argument("-n", type=int, default=10, help="how many (default 10)")
    a = ap.parse_args(argv)
    # Never start a server: a scheduled save must not create one when Rex
    # is not running.
    rex = Rex(server=a.server, rex=a.rex, autostart=False)
    try:
        return {"save": cmd_save, "restore": cmd_restore, "list": cmd_list}[a.cmd](
            a, rex
        )
    except (RuntimeError, ValueError) as e:
        print(f"rexsnap: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
