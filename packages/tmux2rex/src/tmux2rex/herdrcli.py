"""Command line: ``rex2herdr``."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from tmux2rex import __version__
from tmux2rex.build import Rex
from tmux2rex.config import load
from tmux2rex.rex2herdr import Herdr, migrate
from tmux2rex.rexsnap import save

EPILOG = """\
typical use (on each machine, with herdr running there):
  rex2herdr --plan              # print the herdr commands; change nothing
  rex2herdr                     # rebuild every Rex session in herdr
  rex2herdr --sessions a,b      # only these sessions

Each pane gets its agent's resume command typed in quotes at the prompt,
never run. To run one, put "eval " in front of it (Ctrl-A, type eval and
a space, Enter); to drop it, clear the line (Ctrl-U). Rex is only read. Start an agent in herdr only after quitting its Rex copy: two
copies of one conversation conflict.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rex2herdr",
        description="Recreate this machine's Rex sessions in herdr, with each "
        "agent's resume command waiting, unsubmitted, in its pane.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--snapshot", help="rexsnap snapshot to use (default: take one now)")
    ap.add_argument("--sessions", help="only these Rex session labels (comma-separated)")
    ap.add_argument("--plan", action="store_true", help="print the herdr commands only")
    ap.add_argument("--no-queue", action="store_true",
                    help="rebuild the layout but type no commands")
    ap.add_argument("--herdr-session", help="herdr session (herdr --session); default: default")
    ap.add_argument("--herdr", default="herdr", help="herdr executable")
    ap.add_argument("--server", help="Rex server (rex -S); default: the local one")
    ap.add_argument("--rex", default="rex", help="rex executable")
    ap.add_argument("--config", help="tmux2rex config file (agent accounts)")
    ap.add_argument("--json", action="store_true", help="JSON output")
    a = ap.parse_args(argv)
    try:
        if a.snapshot:
            snap = json.loads(Path(a.snapshot).read_text())
        else:
            target = a.server or os.environ.get("REX_SERVER")
            if target and not target.startswith("unix://"):
                raise RuntimeError(
                    "agents are found from this machine's processes: run rex2herdr "
                    "on the machine whose Rex server holds the sessions"
                )
            rex = Rex(server=a.server, rex=a.rex, autostart=False)
            # A scratch file: never adds to (or prunes) rexsnap's history.
            with tempfile.TemporaryDirectory() as tmp:
                _, snap = save(rex, load(a.config), Path(tmp) / "snap.json")
        h = Herdr(plan=a.plan, session=a.herdr_session, herdr=a.herdr)
        only = [s for s in (a.sessions or "").split(",") if s]
        res = migrate(h, snap, only, queue=not a.no_queue)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"rex2herdr: {e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({**res, "commands": h.printed}, indent=1))
        return 0
    if a.plan:
        print("\n".join(h.printed))
        print()
    verb = "would build" if a.plan else "built"
    for s in res["built"]:
        print(f"{verb} workspace {s}")
    for s in res["skipped"]:
        print(f"SKIPPED {s['session']}: {s['why']}")
    for q in res["queued"]:
        mark = "" if q["exact"] else "  (check before running)"
        print(f"  {'would queue' if a.plan else 'queued'} {q['pane']}: {q['command']}{mark}")
    for n in res["notes"]:
        print(f"  note: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
