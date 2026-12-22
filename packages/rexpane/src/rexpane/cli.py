"""The rexpane command."""

from __future__ import annotations

import argparse
import copy
import json
import math
import shlex
import shutil
import sys
import threading
import time
from pathlib import Path

from rexpane import __version__, rexio
from rexpane.cards import Card, Store, refresh
from rexpane.config import Config, ConfigError, load
from rexpane.rank import Result, rank
from rexpane.rexio import lua_source
from rexpane.summarize import summarizer

BLURB = 110


def store_for(cfg: Config) -> Store:
    """The card store under the configured state folder."""
    return Store(cfg.state_dir / "cards.json")


def blurb(card: Card) -> str:
    """One line about the card, shortened for one row.

    A model's summary leads with its point; a raw screen ends with the
    latest output, so its last line of real words is used.
    """
    lines = [ln for ln in card.summary.splitlines() if ln.strip()]
    if not card.summarized:
        lines = [ln for ln in lines if len(ln.split()) >= 3][::-1] or lines[::-1]
    text = lines[0] if lines else card.cwd
    return text if len(text) <= BLURB else text[: BLURB - 1] + "…"


def name(card: Card) -> str:
    """What a person would call the pane."""
    return card.title or card.label or card.session


def match_json(card: Card, score: float) -> dict:
    """One match, as ``rank --json`` prints it."""
    return {"id": card.id, "host": card.host, "session": card.session,
            "session_id": card.session_id, "window_id": card.window_id,
            "block_id": card.block_id, "name": name(card), "app": card.app,
            "cwd": card.cwd, "state": card.state, "score": round(score, 3),
            "owner_pid": card.owner_pid,
            "blurb": blurb(card)}


def rank_json(res: Result, error: str | None = None) -> dict:
    """A ranking, as ``rank --json`` prints it."""
    return {"ran": True, "ranker": res.ranker, "confident": res.confident,
            "error": error,
            "matches": [match_json(m.card, m.score) for m in res.matches]}


def rank_cards(
    cfg: Config, task: str, cards: list[Card], deadline: float | None = None
) -> tuple[Result, str | None]:
    """Rank with the configured ranker, falling back to shared words.

    Args:
        cfg: The config; its ranker is used first.
        task: What the person needs to do.
        cards: The cards to rank.
        deadline: Seconds the configured ranker may take before the words
            ranker answers instead (none: as long as its own timeouts allow).

    Returns:
        The result and, when the configured ranker failed or ran out of
        time, why.
    """
    words = copy.deepcopy(cfg)
    words.ranker.kind = "words"
    if cfg.ranker.kind == "words":
        return rank(cfg, task, cards), None
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["result"] = rank(cfg, task, cards)
        except Exception as e:  # noqa: BLE001 - reported below
            box["error"] = e

    # A daemon thread: a stalled model request can't keep rexpane running
    # once the words answer is printed.
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(None if deadline is None else min(deadline, threading.TIMEOUT_MAX))
    if t.is_alive():
        why = f"ranker took over {deadline:g}s, used words"
        return rank(words, task, cards), why
    if "error" in box:
        return rank(words, task, cards), f"ranker failed, used words: {box['error']}"
    return box["result"], None  # type: ignore[return-value]


def host_named(cfg: Config, host: str) -> rexio.Host:
    """The configured host called ``host``."""
    for h in cfg.hosts:
        if h.name == host:
            return h
    raise SystemExit(f"rexpane: no host named {host!r} in the config")


def cmd_refresh(cfg: Config, args: argparse.Namespace) -> int:
    first = True
    while True:
        if not first:
            # Re-read the config each round, so a change such as
            # private = true takes effect without a restart.
            try:
                cfg = load(args.config)
            except (ConfigError, OSError) as e:
                print(f"rexpane: {e}; skipping this refresh", file=sys.stderr,
                      flush=True)
                time.sleep(args.watch)
                continue
        first = False
        wanted = any(h.summarizer for h in cfg.hosts)
        summarize = summarizer(cfg) if wanted else None
        rep = refresh(cfg, store_for(cfg), rexio.Live(), summarize=summarize)
        if args.json:
            print(json.dumps(rep), flush=True)
        else:
            for h, r in rep["hosts"].items():
                state = "ok" if r["ok"] else "FAILED"
                extra = f" ({r['error']})" if r["error"] else ""
                print(f"{h}: {state}, {r['agents']} agent panes, "
                      f"{r['rebuilt']} cards rebuilt{extra}", flush=True)
        if not args.watch:
            return 0 if all(r["ok"] for r in rep["hosts"].values()) else 1
        time.sleep(args.watch)


def cmd_cards(cfg: Config, args: argparse.Namespace) -> int:
    cards = list(store_for(cfg).load().values())
    if args.json:
        print(json.dumps({"ran": True, "cards": [vars(c) for c in cards]}))
        return 0
    if not cards:
        print("No cards yet. Run: rexpane refresh")
    for c in cards:
        print(f"{c.id}  [{c.app}, {c.state}]  {name(c)}\n    {blurb(c)}")
    return 0


def cmd_rank(cfg: Config, args: argparse.Namespace) -> int:
    task = " ".join(args.task).strip()
    if not task:
        raise SystemExit("rexpane: say what you need to do")
    # Cards of a host no longer in the config are left out: its privacy
    # setting is gone with it.
    hosts = {h.name for h in cfg.hosts}
    cards = [c for c in store_for(cfg).load().values() if c.host in hosts]
    res, error = rank_cards(cfg, task, cards, args.deadline)
    if args.json:
        print(json.dumps(rank_json(res, error)))
        return 0
    if error:
        print(f"({error})", file=sys.stderr)
    if not cards:
        print("No agent panes known yet. Run: rexpane refresh")
    for i, m in enumerate(res.matches, 1):
        print(f"{i}. {name(m.card)}  [{m.card.host} · {m.card.session}]  "
              f"{m.score:.0%}\n   {blurb(m.card)}")
    if cards and not res.confident:
        print("No pane looks like a good fit; this may need a new session.")
    return 0


def cmd_focus(cfg: Config, args: argparse.Namespace) -> int:
    card = store_for(cfg).load().get(args.card)
    if card is None:
        out = {"ran": True, "error": f"no card {args.card!r}; run rexpane refresh"}
        print(json.dumps(out) if args.json else out["error"])
        return 1
    if card.host not in {h.name for h in cfg.hosts}:
        out = {"ran": True, "error": f"no host named {card.host!r} in the config"}
        print(json.dumps(out) if args.json else out["error"])
        return 1
    host = host_named(cfg, card.host)
    try:
        window = rexio.focus(host, card.session_id, card.block_id)
        if args.type:
            # Only the agent the card is about, not another one started since.
            # --pid pins the agent the person saw, should the card change.
            rexio.type_text(host, card.session_id, card.block_id, args.type,
                            card.app, args.pid or card.owner_pid)
        if args.app:
            rexio.show(host, args.app, card.session_id, window)
    except rexio.RexError as e:
        out = {"ran": True, "error": str(e)}
        print(json.dumps(out) if args.json else f"rexpane: {e}")
        return 1
    out = {"ran": True, "error": None, "host": card.host,
           "session_id": card.session_id, "window_id": window,
           "block_id": card.block_id}
    print(json.dumps(out) if args.json else
          f"Focused {name(card)} in session {card.session} on {card.host}")
    return 0


def lua_text(command: list[str], key: str, type_task: bool) -> str:
    """The Rex config file that adds the Find Pane action."""
    text = lua_source("action")
    words = ", ".join(rexio.lua_string(w) for w in command)
    text = text.replace('{ "@REXPANE@" }', "{ " + words + " }")
    text = text.replace("@TYPE_TASK@", "true" if type_task else "false")
    # ssh hands its arguments to the remote shell, so they must be quoted.
    remote = Path(command[0]).name == "ssh"
    text = text.replace("@QUOTE@", "true" if remote else "false")
    return text.replace('"@KEY@"', rexio.lua_string(key))


def cmd_lua(cfg: Config, args: argparse.Namespace) -> int:
    if args.command:
        command = shlex.split(args.command)
        if not command:
            raise SystemExit("rexpane: --command is empty")
    else:
        command = [shutil.which("rexpane") or sys.argv[0]]
        if args.config:
            # Rex must read the same config this command did.
            command += ["--config", str(args.config.expanduser().resolve())]
    text = lua_text(command, args.key, args.type_task)
    if not args.install:
        print(text, end="")
        return 0
    path = Path(args.install).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(f"Wrote {path}. Add require(\"{path.stem}\") to init.lua beside it, "
          "then run: rex config reload")
    return 0


def seconds(text: str) -> float:
    """A positive, finite number of seconds, for ``--watch`` and ``--deadline``."""
    try:
        v = float(text)
    except ValueError:
        v = float("nan")
    if not (math.isfinite(v) and v > 0):
        raise argparse.ArgumentTypeError(f"not a positive number: {text}")
    return v


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rexpane",
        description="Say what you need to do; jump to the Rex pane whose "
                    "agent is already on it.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--config", type=Path, help="config file to read")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("refresh", help="update the cards from every host")
    r.add_argument("--watch", type=seconds, metavar="SECONDS",
                   help="keep refreshing, this often")
    r.add_argument("--json", action="store_true")

    c = sub.add_parser("cards", help="list the cards")
    c.add_argument("--json", action="store_true")

    k = sub.add_parser("rank", help="the best panes for a task")
    k.add_argument("task", nargs="+")
    k.add_argument("--json", action="store_true")
    k.add_argument("--deadline", type=seconds, metavar="SECONDS",
                   help="fall back to the words ranker after SECONDS")

    f = sub.add_parser("focus", help="focus the pane of a card")
    f.add_argument("card", help="card id, as rank prints it (host/block:...)")
    f.add_argument("--type", metavar="TEXT",
                   help="also paste TEXT into the pane, without Return")
    f.add_argument("--pid", type=int, default=0,
                   help="only type if this process is the pane's agent")
    f.add_argument("--app", metavar="LABEL",
                   help="also switch the Rex app LABEL (see `rex client ls`) "
                   "to the pane; it must be connected to the pane's host")
    f.add_argument("--json", action="store_true")

    lu = sub.add_parser("lua", help="print or install the Rex key binding")
    lu.add_argument("--key", default="cmd+shift+j",
                    help="key for Find Pane; empty for none (palette only)")
    lu.add_argument("--command", help="how Rex runs rexpane, e.g. "
                    "'ssh moby rexpane' (default: this rexpane)")
    lu.add_argument("--type-task", action="store_true",
                    help="paste the task into the chosen pane")
    lu.add_argument("--install", nargs="?", const="~/.config/rex/rexpane.lua",
                    metavar="PATH", help="write the file instead of printing it")
    return p


COMMANDS = {"refresh": cmd_refresh, "cards": cmd_cards, "rank": cmd_rank,
            "focus": cmd_focus, "lua": cmd_lua}


def main(argv: list[str] | None = None) -> int:
    """Run rexpane."""
    args = parser().parse_args(argv)
    try:
        cfg = load(args.config)
    except ConfigError as e:
        print(f"rexpane: {e}", file=sys.stderr)
        return 2
    try:
        return COMMANDS[args.cmd](cfg, args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
