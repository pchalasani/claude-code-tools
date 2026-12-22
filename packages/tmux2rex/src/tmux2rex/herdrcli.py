"""Command lines: ``rex2herdr`` (herdr terminal app) and ``rex2hc`` (Herdr
desktop app). Both share snapshot handling, options and output."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from tmux2rex import __version__
from tmux2rex import migrate_core as core

NOTE = """\
Each pane gets its agent's resume command in quotes on its command line,
never run. To run one, put "eval " in front of it and press Enter; to drop
it, clear the line (Ctrl-U). Rex is only read. Start an agent in herdr only
after quitting its Rex copy: two copies of one conversation conflict.
"""

HERDR_EPILOG = """\
typical use (on each machine, with herdr running there):
  rex2herdr --plan              # print the herdr commands; change nothing
  rex2herdr                     # rebuild every Rex session in herdr
  rex2herdr --sessions a,b      # only these sessions

""" + NOTE

HC_EPILOG = """\
typical use (on the Mac running the Herdr app):
  rex2hc --plan                 # this Mac's Rex sessions; print the commands
  rex2hc                        # rebuild them as Herdr spaces here
  rex2hc --machine moby         # moby's Rex sessions, as spaces on moby
                                #   (a machine from `hc machine ls`; its
                                #   snapshot is taken there over ssh)

""" + NOTE


def _common(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--snapshot", help="rexsnap snapshot to use (default: take one now)")
    ap.add_argument("--sessions", help="only these Rex session labels (comma-separated)")
    ap.add_argument("--plan", action="store_true", help="print the commands only")
    ap.add_argument("--no-queue", action="store_true",
                    help="rebuild the layout but leave no commands")
    ap.add_argument("--server", help="Rex server (rex -S); default: the local one")
    ap.add_argument("--rex", default="rex", help="rex executable")
    ap.add_argument("--config", help="tmux2rex config file (agent accounts)")
    ap.add_argument("--json", action="store_true", help="JSON output")


def _run(
    a: argparse.Namespace,
    make_target: Callable[[argparse.Namespace], core.Target],
    migrate: Callable[..., dict],
    ssh: str | None = None,
) -> int:
    t = None
    try:
        if a.snapshot:
            snap = json.loads(Path(a.snapshot).read_text())
        else:
            snap = core.take_snapshot(a.server, a.rex, a.config, ssh=ssh)
        t = make_target(a)
        only = [s for s in (a.sessions or "").split(",") if s]
        res = migrate(t, snap, only, queue=not a.no_queue)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{Path(sys.argv[0]).name}: {e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({**res, "commands": t.printed}, indent=1))
        return 0
    if a.plan:
        print("\n".join(t.printed))
        print()
    verb = "would build" if a.plan else "built"
    for s in res["built"]:
        print(f"{verb} {s}")
    for s in res["skipped"]:
        print(f"SKIPPED {s['session']}: {s['why']}")
    for q in res["queued"]:
        mark = "" if q["exact"] else "  (check before running)"
        print(f"  {'would queue' if a.plan else 'queued'} {q['pane']}: {q['command']}{mark}")
    for n in res["notes"]:
        print(f"  note: {n}")
    return 0


def main_herdr(argv: list[str] | None = None) -> int:
    from tmux2rex.rex2herdr import Herdr, migrate

    ap = argparse.ArgumentParser(
        prog="rex2herdr",
        description="Recreate this machine's Rex sessions in the herdr terminal "
        "app, with each agent's resume command waiting, unsubmitted, in its pane.",
        epilog=HERDR_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _common(ap)
    ap.add_argument("--herdr-session", help="herdr session (herdr --session); default: default")
    ap.add_argument("--herdr", default="herdr", help="herdr executable")
    a = ap.parse_args(argv)
    return _run(a, lambda a: Herdr(plan=a.plan, session=a.herdr_session, herdr=a.herdr),
                migrate)


def main_hc(argv: list[str] | None = None) -> int:
    from tmux2rex.rex2hc import HerdrApp, migrate

    ap = argparse.ArgumentParser(
        prog="rex2hc",
        description="Recreate Rex sessions in the Herdr desktop app, on the same "
        "machine, with each agent's resume command waiting, unsubmitted, in its pane.",
        epilog=HC_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _common(ap)
    ap.add_argument("--machine", help="hc machine whose Rex sessions to move "
                    "(default: this Mac); also its ssh name")
    ap.add_argument("--herdr-app", default="herdr-app", help="herdr-app executable")
    ap.add_argument("--hc", default="herdr-core", help="herdr-core executable")
    a = ap.parse_args(argv)
    return _run(
        a,
        lambda a: HerdrApp(plan=a.plan, machine=a.machine, app=a.herdr_app, hc=a.hc),
        migrate,
        ssh=a.machine,
    )


def main_balance(argv: list[str] | None = None) -> int:
    from tmux2rex.rex2hc import HerdrApp, balance

    ap = argparse.ArgumentParser(
        prog="herdr-balance",
        description="Make every pane in a Herdr desktop app tab the same size "
        "(default: the tab the window shows).",
    )
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--tab", help="tab id from `herdr-app ls` (machine/tb…)")
    ap.add_argument("--herdr-app", default="herdr-app", help="herdr-app executable")
    ap.add_argument("--hc", default="herdr-core", help="herdr-core executable")
    a = ap.parse_args(argv)
    try:
        tab = balance(HerdrApp(app=a.herdr_app, hc=a.hc), a.tab)
    except (RuntimeError, OSError, ValueError) as e:
        print(f"herdr-balance: {e}", file=sys.stderr)
        return 2
    print(f"balanced {tab}")
    return 0


# Older launchers of rex2herdr import ``main``.
main = main_herdr

if __name__ == "__main__":
    sys.exit(main_herdr())
