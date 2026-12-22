"""``rexsnap``: save which agent runs in each Rex pane, and bring them back.

Rex restores its sessions after a server restart or crash (windows, splits,
names, folders and block ids), but each terminal comes back as a fresh
shell. ``rexsnap save`` records, for every block, the Claude Code or Codex
session (or the exact program) running there, plus the session layouts.
``rexsnap restore`` resumes each one in the same block. When a saved session
is gone (a server too old to restore sessions, or one started with
``--restore=false``), restore first rebuilds it from the saved layout.

Save only reads. Restore types a command only into a block whose shell is
idle, never twice for one agent session, and never while that session still
runs somewhere on this machine. Each resumed agent session gets a first
message (``restore_prompt`` in the config), by default asking it to restart
the background work it had running.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote

from tmux2rex.build import (
    Rex,
    exact_command,
    pending_command,
    quote,
    wait_ready,
)
from tmux2rex.claudetitle import check_titles
from tmux2rex.config import CONTROL, Config
from tmux2rex.procs import ProcessTable, strip_ansi, tail
from tmux2rex.scan import SHELLS, add_resume, describe
from tmux2rex.start import (
    _claude_record_pids,
    _session_refs,
    pi_in_folder,
    still_running,
)

# REXSNAP_STATE_DIR moves it (tests run the CLI against a throwaway server).
STATE_DIR = Path(
    os.environ.get("REXSNAP_STATE_DIR") or Path.home() / ".local" / "state" / "rexsnap"
)
KEEP = 50  # snapshots kept; older ones are deleted by save
SETTLE_S = 10.0  # how long restore waits for busy-looking shells
IDLE_CHECKS = 3  # checks in a row a shell must look idle
TERMINAL = "com.superlogical.terminal"
# Labels Rex makes up for unnamed windows and blocks: not worth copying.
DEFAULT_LABEL = re.compile(r"^((Window|Block) [0-9a-f]{8}|shell)$")


def _named(label: str | None) -> bool:
    """True if ``label`` was chosen by someone, not made up by Rex."""
    return bool(label) and not DEFAULT_LABEL.match(label)


def _json(rex: Rex, *args: str) -> dict:
    """``rex ARGS`` (which must print JSON), parsed.

    Raises:
        RuntimeError: If rex fails.
    """
    r = subprocess.run(rex.argv(*args), capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"rex {' '.join(args[:3])}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def block_process(rex: Rex, sess: str, block: str) -> dict | None:
    """A terminal block's process info (rex block call process), or None."""
    try:
        return _json(rex, "block", "call", "-s", sess, "-b", block, "process")
    except (RuntimeError, ValueError):
        return None


def block_screen(rex: Rex, sess: str, block: str) -> list[str]:
    """The rows a terminal block shows now, as drawn: the last ``rows``
    physical lines of its text, blank ones kept (none if unreadable)."""
    try:
        size = _json(rex, "block", "call", "-s", sess, "-b", block, "size")
        text = _json(
            rex, "block", "call", "-s", sess, "-b", block, "format",
            json.dumps({"format": "text", "trim": True}),
        )
    except (RuntimeError, ValueError):
        return []
    rows = size.get("rows") if isinstance(size, dict) else None
    content = text.get("content") if isinstance(text, dict) else None
    if not isinstance(rows, int) or rows <= 0 or not isinstance(content, str):
        return []
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the text ends with a newline, not with an empty row
    return lines[-rows:]


def block_title(rex: Rex, sess: str, block: str, pid: int | None) -> str | None:
    """A terminal block's title, if process ``pid`` set it; else None.

    Rex keeps a title after the program that set it exits, so a title set
    by an earlier program in the pane says nothing about this one.
    """
    try:
        title = _json(rex, "block", "call", "-s", sess, "-b", block, "title")
    except (RuntimeError, ValueError):
        return None
    if not isinstance(title, dict) or not pid:
        return None
    owner = title.get("owner") or {}
    return title.get("title") if owner.get("pid") == pid else None


def shell_pid(proc: dict, procs: ProcessTable) -> int | None:
    """Pid of the block's shell: its child, or the child of macOS's login."""
    child = (proc.get("child") or {}).get("pid")
    if not child:
        return None
    if (proc.get("child") or {}).get("name") == "login":
        kids = procs.kids.get(child, [])
        return kids[0] if len(kids) == 1 else None
    return child


def idle_shell(proc: dict | None) -> bool:
    """True if the block's foreground process is its own top shell.

    A shell started from that shell (``bash script.sh`` waiting in
    ``read``) has the top shell among its ancestors, and a shell given a
    script or ``-c`` has arguments: neither counts.
    """
    fg = (proc or {}).get("foreground") or {}
    if Path(fg.get("name") or fg.get("path") or "").name.lstrip("-") not in SHELLS:
        return False
    if not all(a.get("name") == "login" for a in (proc or {}).get("ancestors") or []):
        return False
    # `exec bash script.sh` is a program too: an interactive shell has only
    # options after its name.
    r = subprocess.run(
        ["ps", "-o", "command=", "-p", str(fg.get("pid") or 0)],
        capture_output=True, text=True,
    )
    argv = r.stdout.split()
    return bool(argv) and all(w.startswith("-") for w in argv[1:])


def settle(
    rex: Rex, sess: str, blocks: list[str], timeout: float = SETTLE_S
) -> dict[str, dict | None]:
    """Each block's process info, once its shell is idle or time runs out.

    Right after a server starts, restored shells are still running their
    startup files, so a block can look busy, then idle between two startup
    commands, then busy again. A shell counts as idle once it has looked
    idle for ``IDLE_CHECKS`` checks in a row.
    """
    found: dict[str, dict | None] = {}
    calm = dict.fromkeys(blocks, 0)
    waiting, end = list(blocks), time.time() + timeout
    while waiting:
        for b in waiting:
            found[b] = block_process(rex, sess, b)
            calm[b] = calm[b] + 1 if idle_shell(found[b]) else 0
        waiting = [b for b in waiting if found[b] and calm[b] < IDLE_CHECKS]
        if not waiting or time.time() > end:
            break
        time.sleep(0.4)
    # A shell that never stayed idle long enough counts as busy.
    return {b: (p if calm[b] >= IDLE_CHECKS or not p else {**p, "unsettled": True})
            for b, p in found.items()}


def leaves(node: dict) -> list[str]:
    """Block ids of a layout tree, left/top first."""
    if "split" not in node:
        return [node["block_id"]] if node.get("block_id") else []
    s = node["split"]
    return leaves(s["before"]) + leaves(s["after"])


def split_plan(node: dict) -> list[tuple[str, str, str, int]]:
    """Splits that rebuild a layout tree from its first block.

    Returns:
        ``(anchor, new, direction, percent)`` per split, in order: split
        block ``anchor`` toward ``direction`` (right or below), giving the
        new block (``new`` in the saved layout) ``percent`` of the space.
    """
    if "split" not in node:
        return []
    s = node["split"]
    before, after = leaves(s["before"]), leaves(s["after"])
    if not before or not after:
        return split_plan(s["before"]) + split_plan(s["after"])
    side = "right" if s.get("direction") == "horizontal" else "below"
    pct = min(99, max(1, round((1 - float(s.get("ratio", 0.5))) * 100)))
    return [(before[0], after[0], side, pct)] + (
        split_plan(s["before"]) + split_plan(s["after"])
    )


def _tiled(window: dict) -> dict:
    """A window's tiled layout tree (empty if it has none)."""
    for layer in window.get("layers", []):
        if layer.get("kind") == "tiled":
            return layer.get("layout") or {}
    return {}


def _floating(window: dict) -> list[str]:
    """Block ids in a window's floating layers."""
    return [
        b["block_id"]
        for layer in window.get("layers", [])
        if layer.get("kind") != "tiled"
        for b in layer.get("blocks", [])
    ]


def save(rex: Rex, cfg: Config, out: Path | None = None) -> tuple[Path, dict]:
    """Record every session's layout and what runs in each terminal block.

    Args:
        rex: The Rex server to read.
        cfg: Settings (agent accounts).
        out: Snapshot file; a new one in ``STATE_DIR`` when None.

    Returns:
        The snapshot path and its contents.
    """
    where, inst = server_info(rex)
    procs = ProcessTable.read()
    sessions, entries = [], []
    for s in _json(rex, "ls", "--json").get("sessions", []):
        view = _json(rex, "session", "inspect", s["session_id"], "--json")
        blocks = []
        for w in view.get("windows", []):
            for layer in w.get("layers", []):
                for b in layer.get("blocks", []):
                    e = {
                        "block_id": b["block_id"],
                        "label": b.get("label"),
                        "window_id": w["window_id"],
                        "terminal": b.get("creator_name") == TERMINAL,
                        "key": f"{view['label']}/{b['block_id'][-12:]}",
                    }
                    proc = block_process(rex, s["session_id"], b["block_id"])
                    fg = (proc or {}).get("foreground") or {}
                    e["pane_current_path"] = fg.get("cwd") or ""
                    root = shell_pid(proc, procs) if proc else None
                    if e["terminal"] and root:
                        e.update(describe(root, procs, cfg))
                        if e["agent"]:
                            e["title"] = block_title(
                                rex, s["session_id"], b["block_id"], e["agent_pid"]
                            )
                        if e["agent"] in ("codex", "pi") and not e["session_id"]:
                            # Threads of a shared Codex server are told apart
                            # by the title Codex sets (<name> | <folder>), the
                            # folder in its status line, and the screen text;
                            # Pi sessions by the screen text.
                            text = rex.capture(s["session_id"], b["block_id"])
                            e["tail_plain"] = tail(strip_ansi(text or ""), 200)
                            e["screen"] = block_screen(
                                rex, s["session_id"], b["block_id"]
                            )
                    else:
                        e.update(agent=None, processes=[], resume=None)
                    blocks.append(e)
                    entries.append(e)
        sessions.append(
            {
                "session_id": view["session_id"],
                "label": view["label"],
                "windows": view.get("windows", []),
                "blocks": blocks,
            }
        )
    running = [e for e in entries if e.get("agent")]
    check_titles(running)
    add_resume(running, procs, cfg)
    for e in entries:
        e.pop("tail_plain", None)  # screen text can hold secrets
        e.pop("screen", None)
        e["command"] = pending_command(e) if e.get("terminal") else None
        e["exact"] = bool(e["command"]) and exact_command(e)
    if server_info(rex)[1] != inst:
        raise RuntimeError("the Rex server restarted during the save; nothing saved")
    snap = {
        "version": 1,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": socket.gethostname(),
        "server": where,
        "instance": inst,
        "sessions": sessions,
    }
    if out is None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        out = STATE_DIR / f"snap-{time.strftime('%Y%m%d-%H%M%S')}.json"
        out.write_text(json.dumps(snap, indent=1))
        prune()
    else:
        out.write_text(json.dumps(snap, indent=1))
    return out, snap


def prune() -> None:
    """Keep the newest ``KEEP`` snapshots, plus the newest of each earlier
    server start: after an unnoticed crash, scheduled saves must not push
    out the last snapshot that knows the agents."""
    snaps = sorted(STATE_DIR.glob("snap-*.json"))
    last_of: dict[tuple, Path] = {}
    for path in snaps:
        try:
            snap = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        last_of[(snap.get("host"), snap.get("server"), snap.get("instance"))] = path
    keep = set(snaps[-KEEP:]) | set(last_of.values())
    for path in snaps:
        if path not in keep:
            path.unlink()


def server_info(rex: Rex) -> tuple[str, str]:
    """The address the server answers on and its instance id (``rex server
    status``), so the default server has one name whether or not REX_SERVER
    is set, and each start of a server is told apart.

    Raises:
        RuntimeError: If the server does not answer.
    """
    r = subprocess.run(rex.argv("server", "status"), capture_output=True, text=True)
    m = re.search(r"^endpoint:\s*(\S+)", r.stdout, re.M)
    if r.returncode or not m:
        raise RuntimeError(f"no Rex server answers: {r.stderr.strip()}")
    inst = re.search(r"^instance:\s*(\S+)", r.stdout, re.M)
    return unquote(m.group(1)), inst.group(1) if inst else ""


def latest(rex: Rex) -> Path:
    """The snapshot to restore: the newest one of this server taken before
    it last started, else (no restart since) the newest one.

    A scheduled save keeps running after a crash, so the newest snapshot
    may already show the restarted server, with its agents gone; the one
    from before the restart is the one that knows them.

    Raises:
        RuntimeError: If there is none.
    """
    where, inst = server_info(rex)
    mine = []
    for path in sorted(STATE_DIR.glob("snap-*.json")):
        try:
            snap = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if snap.get("host") == socket.gethostname() and snap.get("server") == where:
            mine.append((path, snap.get("instance")))
    if not mine:
        raise RuntimeError(f"no snapshots of {where} in {STATE_DIR}: run rexsnap save")
    # A snapshot without an instance id (older rexsnap) cannot be placed.
    before = [path for path, i in mine if i and i != inst]
    return before[-1] if before else mine[-1][0]


def rebuild(rex: Rex, saved: dict) -> tuple[str, dict[str, str], list[str]]:
    """Recreate a saved session that the server no longer has.

    Returns:
        The new session id, a map from saved block ids to new ones, and
        notes about what could not be rebuilt (floating panes).
    """
    by_id = {b["block_id"]: b for b in saved["blocks"]}

    def cwd(bid: str) -> list[str]:
        path = by_id.get(bid, {}).get("pane_current_path")
        return ["-c", path] if path and Path(path).is_dir() else []

    sid, mapping, notes = "", {}, []
    for w in saved["windows"]:
        tree = _tiled(w)
        order = leaves(tree)
        notes += [f"floating pane {b} not rebuilt" for b in _floating(w)]
        if not order:
            continue
        first = order[0]
        if not sid:
            res = _json(
                rex, "new", saved["label"], *cwd(first),
                *(["--window", w["label"]] if _named(w.get("label")) else []),
                "--json",
            )
            sid = res["session_id"]
            mapping[first] = res["initial_windows"][0]["block_ids"][0]
        else:
            res = _json(
                rex, "window", "new", "-s", sid, *cwd(first),
                "--focus=false", "--json",
            )
            mapping[first] = res["block_ids"][0]
            if _named(w.get("label")):
                rex("window", "rename", "-s", sid, res["window_id"], w["label"])
        for anchor, new, side, pct in split_plan(tree):
            res = _json(
                rex, "split", "-s", sid, "-b", mapping[anchor], *cwd(new),
                "--split", side, "--ratio", str(pct), "--focus=false", "--json",
            )
            mapping[new] = res["block_ids"][0]
        for old, bid in mapping.items():
            label = by_id.get(old, {}).get("label")
            if old in order and _named(label):
                rex("block", "rename", "-s", sid, bid, label)
    return sid, mapping, notes


def with_prompt(block: dict, prompt: str) -> str:
    """The block's saved command, with ``prompt`` as the agent's first message
    when the command resumes a Claude Code, Codex or Pi session.

    All take the message as the last argument, after ``--`` so a message
    starting with ``-`` is not read as an option (``claude --resume ID --
    MSG``, ``codex resume ID -- MSG``); anything else is returned unchanged.
    """
    cmd = block["command"]
    if (
        prompt
        and block.get("agent") in ("claude", "codex", "pi")
        and block.get("resume") == cmd
    ):
        if block["agent"] == "pi" and prompt.startswith("@"):
            prompt = " " + prompt  # Pi reads @WORD as a file, even after --
        # Always quoted: zsh expands an unquoted word starting with `=`.
        return f"{cmd} -- {quote(prompt)}"
    return cmd


def restore(
    rex: Rex,
    snap: dict,
    cfg: Config,
    only: list[str] | None = None,
    dry_run: bool = False,
    queue: bool = False,
    prompt: str | None = None,
    panes: set[str] | None = None,
) -> dict:
    """Resume the saved agents and programs, rebuilding missing sessions.

    Args:
        rex: The Rex server (must be on this machine).
        snap: A snapshot from ``save``.
        cfg: Settings (agent accounts).
        only: Restore only these session labels; all when empty.
        dry_run: Report what would happen; change nothing.
        queue: Type each command in quotes at its pane's prompt and leave
            it there, not run (commands whose exact form is unknown too);
            a later restore without ``queue`` runs the exact ones (and sends
            the first message, which a queued line leaves out).
        prompt: First message for each resumed agent session; None uses
            ``cfg.restore_prompt``, empty sends none.
        panes: Start nothing outside these panes (``started`` keys of an
            approved dry run); None for no limit.

    Returns:
        ``{"ran": True, "started", "skipped", "rebuilt", "notes", "prompt"}``;
        ``prompt`` is the message sent ("" when queued); each started or
        skipped item's ``command`` is what is (or would be) typed.

    Raises:
        RuntimeError: If the server is not on this machine.
        ValueError: If the prompt holds control characters, ``!`` (which a
            csh/tcsh pane expands even inside quotes), or is a single word
            (which Claude Code may take for a subcommand, such as ``mcp``).
    """
    prompt = cfg.restore_prompt if prompt is None else prompt
    if CONTROL.search(prompt) or "!" in prompt:
        raise ValueError(
            "the restore prompt must be one line of text without '!' "
            "(a csh/tcsh pane expands it even inside quotes)"
        )
    prompt = prompt.strip()
    if prompt and " " not in prompt:
        raise ValueError(
            "the restore prompt must be more than one word "
            "(Claude Code may read one word, such as 'mcp', as a subcommand)"
        )
    # A queued line is meant to run once its outer quotes are deleted, which
    # a quoted message inside it would break; a later plain restore sends it.
    typed = "" if queue else prompt
    target = rex.server or os.environ.get("REX_SERVER")
    if target and not target.startswith("unix://"):
        raise RuntimeError(
            "restore checks for still-running agents on this machine only: "
            "run it on the machine whose Rex server holds the sessions"
        )
    # Two restores at once could both find a pane idle and both type into it.
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = (STATE_DIR / ".restore.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError("another rexsnap restore is running") from None
    try:
        return _restore(rex, snap, cfg, only or [], dry_run, queue, typed, panes)
    finally:
        lock.close()


def _restore(
    rex: Rex, snap: dict, cfg: Config, only: list[str], dry_run: bool,
    queue: bool, typed: str, panes: set[str] | None = None,
) -> dict:
    """``restore`` itself, run under its lock."""
    here, _ = server_info(rex)
    if snap.get("host") != socket.gethostname() or snap.get("server") != here:
        raise RuntimeError(
            f"this snapshot is of {snap.get('server')} on {snap.get('host')}, "
            f"not of {here} on {socket.gethostname()}"
        )
    live = {s["session_id"]: s["label"] for s in _json(rex, "ls", "--json")["sessions"]}
    # Sessions an earlier restore rebuilt: saved session id -> new ids.
    record = STATE_DIR / "rebuilt.json"
    try:
        moved = json.loads(record.read_text())
    except (OSError, ValueError):
        moved = {}
    procs = ProcessTable.read()
    claude_pids = _claude_record_pids(cfg, procs)
    started, skipped, rebuilt, notes = [], [], [], []
    launched: set[str] = set()
    for saved in snap["sessions"]:
        if only and saved["label"] not in only:
            continue
        todo = [b for b in saved["blocks"] if b.get("command")]
        again = moved.get(saved["session_id"]) or {}
        if saved["session_id"] in live:
            sid = saved["session_id"]
            mapping = {b["block_id"]: b["block_id"] for b in saved["blocks"]}
        elif again.get("session") in live:
            sid, mapping = again["session"], again["blocks"]
        elif saved["label"] in live.values():
            skipped += [
                {"pane": b["key"], "command": with_prompt(b, typed),
                 "why": f"another session is named {saved['label']!r}"}
                for b in todo
            ]
            continue
        elif dry_run:
            # As if rebuilt: tiled panes come back as idle shells.
            rebuilt.append(saved["label"])
            sid = None
            mapping = {x: x for w in saved["windows"] for x in leaves(_tiled(w))}
        else:
            sid, mapping, more = rebuild(rex, saved)
            moved[saved["session_id"]] = {"session": sid, "blocks": mapping}
            record.write_text(json.dumps(moved, indent=1))
            rebuilt.append(saved["label"])
            notes += [f"{saved['label']}: {n}" for n in more]
            for b in todo:
                if b["block_id"] in mapping:
                    wait_ready(rex, sid, mapping[b["block_id"]], None)
        ours = [b for b in todo if b.get("exact") or queue]
        bids = [x for b in ours if (x := mapping.get(b["block_id"]))]
        if sid is None:
            found: dict[str, dict | None] = {x: {"planned": True} for x in bids}
        else:
            found = settle(rex, sid, bids)
        for b in todo:
            item = {"pane": b["key"], "command": with_prompt(b, typed)}
            bid = mapping.get(b["block_id"])
            refs = {b["session_id"]} if b.get("session_id") else _session_refs(b)
            proc = found.get(bid) if bid else None
            if panes is not None and b["key"] not in panes:
                why = "not in the plan you approved"
            elif not b.get("exact") and not queue:
                why = "its exact command is unknown; run it by hand"
            elif bid is None or proc is None:
                why = "its pane is gone"
            elif refs & launched:
                why = "the same session was just resumed in another pane"
            elif not proc.get("planned") and (
                not idle_shell(proc) or proc.get("unsettled")
            ):
                name = (proc.get("foreground") or {}).get("name") or "?"
                why = f"its pane is busy ({name})"
            elif pid := still_running(b, procs, claude_pids, cfg):
                why = f"still running (pid {pid})"
            elif pid := pi_in_folder(b, procs):
                why = f"a Pi in its folder may be this session (pid {pid})"
            else:
                why = None
            if why:
                skipped.append({**item, "why": why})
                continue
            if not dry_run:
                # Look again: the pane may have started something meanwhile.
                now = settle(rex, sid, [bid]).get(bid)
                if not idle_shell(now) or (now or {}).get("unsettled"):
                    skipped.append({**item, "why": "its pane became busy"})
                    continue
                fresh = ProcessTable.read()
                if pid := still_running(b, fresh, _claude_record_pids(cfg, fresh), cfg):
                    skipped.append({**item, "why": f"started elsewhere (pid {pid})"})
                    continue
                # Ctrl-E then Ctrl-U clears anything already typed. Queued,
                # the command is one quoted word (a comment stays a comment)
                # and Enter is not pressed.
                cmd = item["command"]
                line = (cmd if cmd.startswith("#") else quote(cmd)) if queue else cmd
                rex("send", "-s", sid, "-b", bid,
                    "\x05\x15" + line + ("" if queue else "\r"))
            started.append({**item, "block": bid, "queued": queue})
            launched |= refs
    return {
        "ran": True,
        "dry_run": dry_run,
        "queue": queue,
        "prompt": typed,
        "started": started,
        "skipped": skipped,
        "rebuilt": rebuilt,
        "notes": notes,
    }
