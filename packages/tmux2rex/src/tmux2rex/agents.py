"""Find the Claude Code or Codex session running in a tmux pane.

Claude: every interactive Claude process writes ``<home>/sessions/<pid>.json``
naming its session id, so the pid alone identifies the session. Homes are
``~/.claude``, any ``~/.claude-*`` directory, ``$CLAUDE_CONFIG_DIR`` and the
config's ``[accounts]`` entries.

Codex: older TUIs hold their rollout file open; newer ones talk to a shared
per-home background server that holds the files instead. Both are handled.
A Codex process also keeps its subagents' rollouts open, so only rollouts
whose ``session_meta`` says ``thread_source: "user"`` count. Anything that
cannot be matched with certainty is reported as an error, never guessed.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from tmux2rex import codexmatch
from tmux2rex.config import Config
from tmux2rex.procs import ProcessTable, run

_ROLLOUT = re.compile(r"^n(.*/sessions/\d{4}/\d\d/\d\d/rollout-.*\.jsonl)$")
# Flags carried from the original command into the resume command.
_CLAUDE_FLAGS = {"--dangerously-skip-permissions": 0, "--permission-mode": 1}
_CODEX_FLAGS = {
    "--yolo": 0,
    "--dangerously-bypass-approvals-and-sandbox": 0,
    "--full-auto": 0,
    "-a": 1,
    "--ask-for-approval": 1,
    "-s": 1,
    "--sandbox": 1,
}
_FLAGS: dict[str, dict[str, int]] = {"claude": _CLAUDE_FLAGS, "codex": _CODEX_FLAGS}
# The variable that selects an agent's home, and its default home.
_HOMES = {
    "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
    "codex": ("CODEX_HOME", ".codex"),
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent"),
}
_RESUME = {"claude": "--resume", "codex": "resume", "pi": "--session"}


def classify(cmdline: str) -> str | None:
    """``"claude"``, ``"codex"``, ``"pi"`` or None for a command line."""
    argv = cmdline.split()
    if not argv:
        return None
    base = Path(argv[0]).name
    if (
        base == "claude"
        or "/claude/versions/" in argv[0]
        or re.search(r"/\.?claude[^/ ]*/.*/cli\.js", cmdline)
    ):
        return "claude"
    # `node .../bin/codex` wraps a native `.../bin/codex`; helpers such as
    # codex-code-mode-host are not agents.
    if base == "codex" or (
        base == "node" and len(argv) > 1 and Path(argv[1]).name == "codex"
    ):
        # Background services are `codex [-c K=V ...] app-server ...`: the
        # subcommand is the first non-option argument, never a prompt word.
        if _codex_subcommand(argv[2:] if base == "node" else argv[1:]) in (
            "app-server",
            "exec-server",
        ):
            return None
        return "codex"
    # Pi renames its process to plain `pi` once it has started.
    if base == "pi" or (
        base == "node" and len(argv) > 1 and Path(argv[1]).name == "pi"
    ):
        return "pi"
    return None


def _codex_subcommand(args: list[str]) -> str:
    """First non-option argument of a codex command line ("" if none)."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-c", "--config", "-p", "--profile", "-m", "--model"):
            i += 2
            continue
        if not a.startswith("-"):
            return a
        i += 1
    return ""


def claude_homes(cfg: Config) -> list[Path]:
    """Claude config directories to look for live-session records in."""
    home = Path.home()
    homes = [home / ".claude", *sorted(home.glob(".claude-*"))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        homes.append(Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser())
    homes += [Path(h) for h in cfg.accounts]
    seen, out = set(), []
    for h in homes:
        if h.is_dir() and h not in seen:
            seen.add(h)
            out.append(h)
    return out


def claude_session(pid: int, cfg: Config) -> dict | None:
    """The live-session record of a Claude process, with ``_home`` added."""
    for home in claude_homes(cfg):
        rec = home / "sessions" / f"{pid}.json"
        if rec.is_file():
            # A concurrent rewrite can leave trailing bytes after the object.
            data, _ = json.JSONDecoder().raw_decode(rec.read_text())
            data["_home"] = str(home)
            return data
    return None


def codex_name(home: Path, sid: str | None) -> str | None:
    """Latest thread name recorded for a Codex session id."""
    index = home / "session_index.jsonl"
    name = None
    if sid and index.is_file():
        for raw in index.read_text().splitlines():
            if sid in raw:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                # The id must be the record's own, not text in another name.
                if rec.get("id") == sid:
                    name = rec.get("thread_name", name)
    return name


def rollout_info(path: Path, meta: dict) -> dict:
    """Session id, current cwd, name, home and lineage of a main rollout."""
    sid, cwd = meta.get("id"), meta.get("cwd")
    with path.open(errors="replace") as fh:
        for raw in fh:
            if '"turn_context"' not in raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if rec.get("type") == "turn_context" and rec.get("payload", {}).get("cwd"):
                cwd = rec["payload"]["cwd"]
    home = path.parents[4]
    return {
        "rollout": str(path),
        "session_id": sid,
        "cwd": cwd,
        "name": codex_name(home, sid),
        "home": str(home),
        "forked_from": meta.get("forked_from_id"),
    }


def _open_rollouts(pid: int) -> list[tuple[Path, dict]]:
    """Main (non-subagent) rollouts that process ``pid`` holds open."""
    try:
        out = run(["lsof", "-p", str(pid), "-Fn"])
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    found = []
    for line in out.splitlines():
        m = _ROLLOUT.search(line)
        if not m:
            continue
        path = Path(m.group(1))
        try:
            with path.open() as fh:
                meta = json.loads(fh.readline()).get("payload") or {}
        except (OSError, ValueError):
            continue
        src = meta.get("thread_source")
        if src == "subagent" or isinstance(meta.get("source"), dict):
            continue
        found.append((path, meta))
    return found


def codex_session(pid: int) -> dict:
    """The rollout a Codex TUI holds open, or ``{"error": ...}``."""
    mains = [
        (p, m)
        for p, m in _open_rollouts(pid)
        if m.get("thread_source") in ("user", None)
    ]
    if len(mains) != 1:
        return {"error": f"{len(mains)} user rollouts open"}
    return rollout_info(*mains[0])


def daemon_threads(procs: ProcessTable) -> list[dict]:
    """Main threads held open by Codex background app-servers."""
    threads = []
    for pid, line in procs.cmd.items():
        argv = line.split()
        if (
            not argv
            or Path(argv[0]).name != "codex"
            or "app-server" not in argv
            or "unix://" not in line
        ):
            continue
        threads += [rollout_info(p, m) for p, m in _open_rollouts(pid)]
    return threads


def assign_daemon_threads(
    entries: list[dict], procs: ProcessTable, threads: list[dict] | None = None
) -> None:
    """Match Codex panes whose TUI holds no rollout to a server's threads.

    From the TUI's command line: ``resume ID`` is that thread; ``fork ID``
    is the one open thread forked from ID. A bare ``resume`` (or none) is,
    in this order: the one whose messages the screen clearly shows; the
    thread named in the pane's title (``e["title"]``, which Codex sets to
    ``<name> | <folder>``, but which can outlive the program that set it);
    the one unclaimed thread whose current cwd is the pane's, else the one
    whose folder the TUI's status line shows. A pane whose screen or title
    points at a thread another pane holds, and anything else, stays an
    error.

    Args:
        entries: Scanned panes; Codex ones without a session are updated.
        procs: The process table (for each TUI's command line).
        threads: The servers' open threads; read with lsof when None.
    """
    pending = [e for e in entries if e["agent"] == "codex" and not e["session_id"]]
    if not pending:
        return
    threads = daemon_threads(procs) if threads is None else threads
    by_id = {t["session_id"]: t for t in threads}
    claimed = {e["session_id"] for e in entries if e["session_id"]}

    def take(e: dict, t: dict, how: str) -> None:
        claimed.add(t["session_id"])
        e.pop("error", None)
        e.update(
            session_id=t["session_id"],
            agent_home=t["home"],
            rollout=t["rollout"],
            name=t["name"],
            agent_cwd=t["cwd"],
            match=how,
        )

    later = []
    for e in pending:
        argv = procs.cmd.get(e["agent_pid"] or -1, "").split()
        sub = next((w for w in argv if w in ("resume", "fork")), None)
        i = argv.index(sub) + 1 if sub else len(argv)
        arg = argv[i] if i < len(argv) and not argv[i].startswith("-") else ""
        if sub == "resume" and arg in by_id and arg not in claimed:
            take(e, by_id[arg], "server: resume id")
        elif sub == "fork" and arg:
            kids = [
                t
                for t in threads
                if t["forked_from"] == arg and t["session_id"] not in claimed
            ]
            if len(kids) == 1:
                take(e, kids[0], "server: fork of id")
            else:
                e["error"] = f"fork of {arg}: {len(kids)} candidate threads"
        elif sub == "resume" and arg:
            e["error"] = f"resume {arg}: thread not open"
        else:
            later.append(e)

    # The screen comes first: a pane shows its own thread's messages, while
    # a title can outlive the program that set it. Each pane's screen is read
    # against every thread (claimed ones too, so a weaker match never stands
    # in for a taken one); clearest matches claim first. Only a pane whose
    # screen says nothing falls back to its title (full names before cut
    # ones), then to the folder guesses below. A pane whose thread another
    # pane holds stays an error.
    picks, guess = [], []
    for i, e in enumerate(later):
        # What the pane shows now; scrollback above may be an earlier
        # program's. With no capture taken, the bottom of the text; with a
        # capture that failed (empty), no screen evidence at all.
        screen = e.get("screen")
        if screen is None:
            screen = (e.get("tail_plain") or [])[-codexmatch.SCREEN_LINES :]
        best = codexmatch.best_by_text(screen, threads) if screen else None
        if not best and screen and codexmatch.screen_unclear(screen, threads):
            e["error"] = "its screen matches more than one thread"
            continue
        named = codexmatch.by_title(e.get("title"), threads)
        if best:
            how = "server: screen shows this thread's messages"
            picks.append((0, -best[1], i, e, best[0], how))
        elif len(named) == 1:
            cut = (codexmatch.title_name(e.get("title")) or ("", False))[1]
            how = "server: thread name in pane title"
            picks.append((2 if cut else 1, 0, i, e, named[0], how))
        else:
            guess.append(e)
    for *_, e, t, how in sorted(picks, key=lambda x: x[:3]):
        if t["session_id"] in claimed:
            e["error"] = "its thread is in another pane"
        else:
            take(e, t, how)
    for e in guess:
        free = [t for t in threads if t["session_id"] not in claimed]
        same = [t for t in free if t["cwd"] == e["pane_current_path"]]
        status = "\n".join(e.get("tail_plain", [])[-5:])
        shown = [
            t
            for t in free
            if t["cwd"]
            and re.search(r"(?<![\w.-])" + re.escape(Path(t["cwd"]).name[:12]), status)
        ]
        # The two signals must not disagree: a TUI that moved to a subfolder
        # shows that folder, while another thread may sit in the pane's cwd.
        if len(same) == 1 and (not shown or shown == same):
            take(e, same[0], "server: only open thread in pane cwd")
        elif not same and len(shown) == 1:
            take(e, shown[0], "server: thread folder shown in status line")
        else:
            e["error"] = (
                f"{len(same)} open threads in pane cwd, "
                f"{len(shown)} shown in status line"
            )


def kept_flags(kind: str, argv: str | list[str]) -> list[str]:
    """Permission/sandbox flags of the original command, to resume with.

    ``argv`` is the exact argument list when known; a string (a typed or
    ``ps`` command line) is split like a shell would, so a flag mentioned
    inside a quoted prompt is not mistaken for a real one.
    """
    table = _FLAGS.get(kind, {})
    if isinstance(argv, list):
        words = argv
    else:
        try:
            words = shlex.split(argv)
        except ValueError:
            return []
    out: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":  # everything after is a prompt or arguments, not flags
            break
        name, _, val = w.partition("=")
        prev = words[i - 1] if i else ""
        # A word right after an option we do not know may be that option's
        # value (`--system-prompt --dangerously-...`): never read it as a
        # flag. Missing a flag only makes the resume more cautious.
        after_unknown = (
            prev.startswith("-") and "=" not in prev and prev not in table and i > 1
        )
        if name in table and not after_unknown:
            if table[name] and not val and i + 1 < len(words):
                out += [w, words[i + 1]]
                i += 1
            else:
                out.append(w)
        i += 1
    return out


def resume_cmd(
    kind: str,
    cwd: str,
    sid: str,
    home: str | None,
    argv: str | list[str],
    cfg: Config,
) -> str:
    """The command that resumes session ``sid`` of ``kind`` in ``cwd``.

    An ``[accounts]`` entry for the home supplies its command; another home
    is selected with ``env VAR=home`` (``_HOMES`` names VAR) and the default
    one with ``env -u VAR``, so neither an exported variable nor a shell
    function picks a different account.
    """
    var, folder = _HOMES[kind]
    default = str(Path.home() / folder)
    flags = "".join(f" {shlex.quote(f)}" for f in kept_flags(kind, argv))
    verb = f"{_RESUME[kind]} {shlex.quote(sid)}"
    if home and home in cfg.accounts:
        prog = cfg.accounts[home]
    elif home and home != default:
        # `env` works from any shell (tcsh included) and skips shell
        # functions that would force another home.
        prog = f"env {var}={shlex.quote(home)} {kind}"
    else:
        # The default home: drop any exported account variable, and run the
        # program itself (`env` skips shell functions and aliases), so it is
        # this home that resumes, not a wrapper's.
        prog = f"env -u {var} {kind}"
    return f"cd {shlex.quote(cwd)} && {prog}{flags} {verb}"


# The messages Claude Code and Codex print when they exit; the resume
# command must follow the message closely.
_HINTS = [
    (
        "claude",
        re.compile(
            r"Resume this session with:?\s*\n?\s*claude (?:--resume|-r) "
            r'("[^"\n]+"|[A-Za-z0-9_.-]{4,})'
        ),
    ),
    (
        "codex",
        re.compile(r"To continue this session, run:?\s+codex resume ([0-9a-f-]{8,})"),
    ),
]
HINT_WINDOW = 8  # the hint must be within this many non-blank final lines


def scrollback_hint(plain_tail: list[str], cwd: str, cfg: Config) -> str | None:
    """Resume command for an exited session whose hint ends the scrollback.

    Claude prints "Resume this session with: claude --resume NAME" and
    Codex "To continue this session, run codex resume ID" when they exit.
    Only such a message near the very end counts (within ``HINT_WINDOW``
    non-blank lines, i.e. only prompts follow it), so a resume command that
    merely appears in a pane's output is never queued. The caller only asks
    for panes with nothing running in them.
    """
    lines = [x for x in plain_tail if x.strip()]
    text = "\n".join(lines[-(HINT_WINDOW + 15) :])
    window_start = (
        len("\n".join(lines[-(HINT_WINDOW + 15) : -HINT_WINDOW]))
        if len(lines) > HINT_WINDOW
        else 0
    )
    best: tuple[int, str, str] | None = None
    for kind, pat in _HINTS:
        for m in pat.finditer(text):
            if best is None or m.start() > best[0]:
                best = (m.start(), kind, m.group(1).strip('"'))
    if best is None or best[0] < window_start:
        return None
    at, kind, ref = best
    # The command that started it, typed at a prompt a few lines up: the
    # last line holding a word that runs this agent (its name or one of its
    # [accounts] commands). Only that command's own flags count, never a
    # flag merely mentioned in output.
    aliases = {c for h, c in cfg.accounts.items() if f".{kind}" in Path(h).name}
    flags: list[str] = []
    alias = None
    for line in reversed(text[:at].splitlines()[-15:]):
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        # The agent must be the line's command: its first word, or right
        # after a prompt symbol (`$`, `❯`, `%`...). A word inside output
        # ("never run claude --dangerously-...") does not count.
        idx = next(
            (
                i
                for i, w in enumerate(words)
                if (w in aliases or Path(w).name == kind)
                and (i == 0 or not re.search(r"\w", words[i - 1]))
            ),
            None,
        )
        if idx is not None:
            flags = kept_flags(kind, words[idx:])
            alias = words[idx] if words[idx] in aliases else None
            break
    prog = alias or cfg.scrollback.get(kind) or kind
    verb = "--resume" if kind == "claude" else "resume"
    extra = "".join(f" {shlex.quote(f)}" for f in flags)
    return f"cd {shlex.quote(cwd)} && {prog}{extra} {verb} {shlex.quote(ref)}"
