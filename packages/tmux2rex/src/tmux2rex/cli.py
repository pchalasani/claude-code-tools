"""Command line: ``tmux2rex scan | report | build | start``."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from tmux2rex import __version__
from tmux2rex.build import build, pending_command
from tmux2rex.config import load
from tmux2rex.report import report
from tmux2rex.scan import load_inventory, scan
from tmux2rex.start import start

EPILOG = """\
typical use:
  tmux2rex scan --sessions work        # read-only; writes ./tmux2rex-YYYYmmdd-HHMMSS/
  tmux2rex report ARCHIVE              # check it in a browser
  tmux2rex build ARCHIVE --plan        # print the rex commands
  tmux2rex build ARCHIVE               # rebuild in Rex; commands wait in quotes
  tmux2rex start ARCHIVE work          # run them, once their tmux copies exit

The archive holds scrollback, which can contain secrets: keep it local.
Settings: ~/.config/tmux2rex/config.toml (see the docs).
"""


def _sessions(value: str | None) -> list[str]:
    return [s for s in (value or "").split(",") if s]


def _emit(data: dict, as_json: bool, lines: list[str]) -> None:
    print(json.dumps(data, indent=1) if as_json else "\n".join(lines))


def cmd_scan(a: argparse.Namespace) -> int:
    cfg = load(a.config)
    out = Path(a.out or f"tmux2rex-{time.strftime('%Y%m%d-%H%M%S')}")
    entries = scan(out, cfg, set(_sessions(a.sessions)))
    agents = [e for e in entries if e["agent"]]
    bad = [e for e in entries if e.get("error")]
    queued = [e for e in entries if pending_command(e) and not e.get("error")]
    data = {
        "ran": True,
        "ok": not bad,
        "archive": str(out),
        "panes": len(entries),
        "agents": len(agents),
        "queued": len(queued),
        "unresumable": [{"pane": e["key"], "why": e["error"]} for e in bad],
    }
    lines = [
        f"archive: {out}",
        f"{len(entries)} panes, {len(agents)} agents, {len(queued)} commands to queue",
    ]
    lines += [f"  NOT RESUMABLE {e['key']}: {e['error']}" for e in bad]
    lines.append(f"next: tmux2rex report {out}   then: tmux2rex build {out} --plan")
    _emit(data, a.json, lines)
    return 0 if not bad else 1


def cmd_report(a: argparse.Namespace) -> int:
    path = report(Path(a.archive), load_inventory(Path(a.archive)))
    print(path)
    if a.open:
        import webbrowser

        webbrowser.open(path.resolve().as_uri())
    return 0


def cmd_build(a: argparse.Namespace) -> int:
    archive = Path(a.archive)
    res = build(
        archive,
        load_inventory(archive),
        _sessions(a.sessions),
        a.plan,
        a.server,
        a.prompt,
        a.rex,
    )
    if a.plan:
        print("\n".join(res.pop("plan") or []))
        return 0
    res.pop("plan", None)
    lines = []
    for r in res["sessions"]:
        lines.append(
            f"{r['session']}: {r['blocks']}/{r['panes']} panes, "
            f"{r['typed']} commands queued"
        )
        lines += [
            f"  prompt never appeared in {k}: nothing typed there"
            for k in r["prompt_timeouts"]
        ]
    lines.append("ok" if res["ok"] else "NOT OK")
    _emit(res, a.json, lines)
    return 0 if res["ok"] else 1


def cmd_start(a: argparse.Namespace) -> int:
    entries = [
        e for e in load_inventory(Path(a.archive)) if e["session_name"] == a.session
    ]
    if not entries:
        print(f"no tmux session {a.session!r} in {a.archive}", file=sys.stderr)
        return 2
    res = start(
        entries,
        a.session,
        a.only or [],
        a.server,
        a.dry_run,
        a.rex,
        load(a.config),
        Path(a.archive),
    )
    verb = "would start" if a.dry_run else "started"
    lines = [f"{verb}: {s['command']}" for s in res["started"]]
    lines += [f"skipped ({s['why']}): {s['command']}" for s in res["skipped"]]
    _emit(res, a.json, lines or ["nothing queued"])
    return 0


def main(argv: list[str] | None = None) -> None:
    """Entry point."""
    ap = argparse.ArgumentParser(
        prog="tmux2rex",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Move tmux sessions into Rex: same layout, recent scrollback, "
        "and each agent's resume command waiting at its prompt.",
        epilog=EPILOG,
    )
    ap.add_argument("--version", action="version", version=f"tmux2rex {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="read tmux into an archive (changes nothing)")
    p.add_argument("--sessions", help="comma-separated tmux sessions (default: all)")
    p.add_argument("--out", help="archive directory (default: ./tmux2rex-<time>)")
    p.add_argument("--config", help="config file")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("report", help="write ARCHIVE/report.html")
    p.add_argument("archive")
    p.add_argument("--open", action="store_true", help="open it in a browser")
    p.set_defaults(func=cmd_report)

    for name, func, helptext in [
        ("build", cmd_build, "recreate archived sessions in Rex, passively"),
        ("start", cmd_start, "run queued commands in a rebuilt session"),
    ]:
        p = sub.add_parser(name, help=helptext)
        p.add_argument("archive")
        if name == "build":
            p.add_argument(
                "--sessions", help="comma-separated tmux sessions (default: all)"
            )
            p.add_argument("--plan", action="store_true", help="print, don't run")
            p.add_argument("--prompt", help="regex that marks a ready shell prompt")
        else:
            p.add_argument("session", help="the session's name")
            p.add_argument(
                "--only",
                action="append",
                help="run only commands containing this text (repeatable)",
            )
            p.add_argument("--dry-run", action="store_true", help="report, run nothing")
        p.add_argument("--server", help="Rex server (as for rex -S)")
        p.add_argument("--config", help="config file")
        p.add_argument("--rex", default="rex", help="rex executable (default: rex)")
        p.add_argument("--json", action="store_true", help="print the result as JSON")
        p.set_defaults(func=func)

    a = ap.parse_args(argv)
    try:
        sys.exit(a.func(a))
    except (RuntimeError, ValueError, OSError) as e:
        print(f"tmux2rex: {e}", file=sys.stderr)
        sys.exit(2)
