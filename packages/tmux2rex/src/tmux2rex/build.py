"""``tmux2rex build``: recreate archived tmux sessions in Rex, passively.

Every tmux session becomes a Rex session with the same label, every window
a Rex window (tab), and every pane a Rex block in the same place, size and
folder. Each block prints its pane's saved tail, then starts a login shell.
Nothing is launched: where an agent or program was running, its command is
typed at the prompt inside single quotes and never submitted, so pressing
Enter by mistake only gets "command not found". ``tmux2rex start`` (or the
user, by deleting the quotes) runs it later.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from tmux2rex.layout import Node, parse_layout, split_ratios
from tmux2rex.procs import strip_ansi

# tmux names a window after its foreground command; those names say nothing.
NOISE_WINDOW = re.compile(r"^(zsh|bash|sh|fish|node|python[0-9.]*|\d+(\.\d+)+)$")
_LAUNCHERS = re.compile(r"^(python[0-9.]*|node|ruby|perl|bash|sh|zsh|uv|npx)$")


def quote(cmd: str) -> str:
    """``cmd`` as one single-quoted shell word (so it cannot run as typed)."""
    return "'" + cmd.replace("'", "'\\''") + "'"


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def pending_command(e: dict) -> str | None:
    """The command to leave at a pane's prompt, if any.

    A command holding control characters (newline included) is never
    typed: inside a terminal they act as keys (Ctrl-U, Return) even within
    quotes. A comment pointing at the report is typed instead.
    """
    cmd = _pending(e)
    what = e.get("agent") or "a program"
    if cmd and _CONTROL.search(cmd):
        return f"# {what} ran here; its command has control characters, see the report"
    if cmd and _csh_history(cmd):
        # csh/tcsh expand `!` even inside single quotes, so the quoted line
        # would not be inert.
        return f"# {what} ran here; its command has '!', see the report"
    return cmd


def _pending(e: dict) -> str | None:
    if e.get("resume"):
        return e["resume"]
    if e.get("agent"):
        why = e.get("error") or "session id not found"
        return f"# {e['agent']} was running here, but it cannot be resumed: {why}"
    if e.get("processes"):
        cd = f"cd {shlex.quote(e['pane_current_path'])} && "
        if e.get("program_argv"):
            return cd + shlex.join(e["program_argv"])
        # Only ps's space-joined form is known: quoting may be lost, so this
        # is shown for the user to check, and `start` never runs it.
        return cd + e["processes"][0]
    return None


def _csh_history(cmd: str) -> bool:
    """True if csh/tcsh would history-expand ``cmd`` (``!`` even in quotes)."""
    shell = Path(os.environ.get("SHELL") or "/bin/sh").name
    return shell in ("csh", "tcsh") and "!" in cmd


def exact_command(e: dict) -> bool:
    """True if ``pending_command(e)`` reproduces what ran, so it may be run."""
    if _CONTROL.search(_pending(e) or "") or _csh_history(_pending(e) or ""):
        return False
    if e.get("resume"):
        return True
    return bool(e.get("processes")) and bool(e.get("program_argv"))


def block_label(e: dict) -> str | None:
    """Label for a pane's Rex block: the session name, else the program."""
    if e.get("name"):
        return str(e["name"])[:128]
    if e.get("processes"):
        argv = e["processes"][0].split()
        # `python /path/agent-tunnel serve` should read as agent-tunnel.
        while len(argv) > 1 and (
            _LAUNCHERS.match(Path(argv[0]).name)
            or argv[0] in ("run", "exec", "tool", "-m")
        ):
            argv = argv[1:]
        return Path(argv[0]).name[:128]
    return None


class Rex:
    """Runs (or, with ``plan``, prints) rex CLI commands.

    Args:
        plan: Print the commands instead of running them.
        server: Rex server to target (``rex -S``), else the local one.
        rex: Path of the rex executable.
        autostart: Let rex start a server when none is running.
    """

    def __init__(
        self,
        plan: bool = False,
        server: str | None = None,
        rex: str = "rex",
        autostart: bool = True,
    ) -> None:
        self.plan, self.server, self.rex = plan, server, rex
        self.autostart = autostart
        self.fake = 0
        self.printed: list[str] = []

    def argv(self, *args: str) -> list[str]:
        """Full command line for ``rex ARGS``."""
        return [
            self.rex,
            *(["-S", self.server] if self.server else []),
            *([] if self.autostart else ["--autostart=false"]),
            *args,
        ]

    def __call__(self, *args: str) -> dict:
        """Run ``rex ARGS``; the JSON result when ``--json`` is passed."""
        cmd = self.argv(*args)
        if self.plan:
            self.printed.append(" ".join(shlex.quote(a) for a in cmd))
            self.fake += 1
            fake = f"block:planned-{self.fake}"
            return {
                "block_ids": [fake],
                "initial_windows": [{"block_ids": [fake]}],
                "window_id": f"window:planned-{self.fake}",
            }
        try:
            out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"{' '.join(cmd[:4])}…: {e.stderr.strip()}") from e
        return json.loads(out) if "--json" in args else {}

    def capture(self, sess: str, block: str, unwrap: bool = False) -> str | None:
        """A block's text (soft-wrapped lines joined with ``unwrap``), or
        None if it cannot be read."""
        r = subprocess.run(
            self.argv(
                "capture", "-s", sess, "-b", block, "--trim",
                *(["--unwrap"] if unwrap else []),
            ),
            capture_output=True,
            text=True,
        )
        return r.stdout if r.returncode == 0 else None


def check_rex(rex: Rex) -> None:
    """Fail clearly if the rex CLI is missing or lacks what build needs.

    Raises:
        RuntimeError: Naming what is missing.
    """
    try:
        new = subprocess.run([rex.rex, "new", "--help"], capture_output=True, text=True)
        split = subprocess.run(
            [rex.rex, "split", "--help"], capture_output=True, text=True
        )
    except FileNotFoundError as e:
        raise RuntimeError("the rex CLI is not on PATH (install Rex first)") from e
    need = [
        ("rex new --shell", "--shell" in new.stdout),
        ("rex split --ratio", "--ratio" in split.stdout),
        ("rex split --label", "--label" in split.stdout),
    ]
    missing = [n for n, ok in need if not ok]
    if missing:
        raise RuntimeError(
            f"this Rex is too old for tmux2rex (needs {', '.join(missing)}); update Rex"
        )


def existing_sessions(rex: Rex) -> set[str]:
    """Labels of the sessions already on the Rex server."""
    data = json.loads(
        subprocess.run(
            rex.argv("ls", "--json"), check=True, capture_output=True, text=True
        ).stdout
    )
    return {s.get("label") for s in data.get("sessions", [])}


def shell_start(e: dict, archive: Path, shell: str, local: bool = True) -> list[str]:
    """``rex new|split`` args that open a pane in its folder, tail replayed.

    On the local server a folder that no longer exists falls back to home;
    for another server the folder is passed as recorded.
    """
    tail = (archive / "panes" / f"{e['key']}.tail.ansi").resolve()
    # bash, zsh, ksh, fish and dash take -il; tcsh and others only -i.
    login = (
        "-il" if Path(shell).name in ("bash", "zsh", "ksh", "fish", "dash") else "-i"
    )
    script = (
        f"cat {shlex.quote(str(tail))} 2>/dev/null; exec {shlex.quote(shell)} {login}"
    )
    cwd = e["pane_current_path"]
    if local and not Path(cwd).is_dir():
        cwd = str(Path.home())
    # /bin/sh runs the replay (its redirection syntax is the same everywhere;
    # tcsh's is not), then hands the pane to the user's shell.
    return ["-c", cwd, "--shell=none", "--", "/bin/sh", "-c", script]


def _split(
    rex: Rex,
    sess: str,
    node: Node,
    anchor: str,
    panes: dict[str, dict],
    archive: Path,
    shell: str,
    blocks: dict[str, str],
) -> None:
    """Split ``anchor`` (already showing node's first pane) into node's layout."""
    if node.pane:
        blocks[node.pane] = anchor
        return
    ids = [anchor]
    for i, ratio in enumerate(split_ratios(node), start=1):
        e = panes[node.children[i].first_pane()]
        extra = ["--label", lab] if (lab := block_label(e)) else []
        res = rex(
            "split",
            "-s",
            sess,
            "-b",
            ids[-1],
            "--split",
            node.axis or "right",
            "--ratio",
            str(ratio),
            "--focus=false",
            "--json",
            *extra,
            *shell_start(e, archive, shell, rex.server is None),
        )
        ids.append(res["block_ids"][0])
    for child, bid in zip(node.children, ids):
        _split(rex, sess, child, bid, panes, archive, shell, blocks)


def _replayed(archive: Path, e: dict) -> int | None:
    """How many lines of scrollback ``shell_start`` replays into a pane
    (none if there is no file), or None if the file cannot be read."""
    tail = archive / "panes" / f"{e['key']}.tail.ansi"
    try:
        return len(strip_ansi(tail.read_text()).rstrip("\n").splitlines())
    except FileNotFoundError:
        return 0
    except (OSError, UnicodeDecodeError):
        return None


def wait_ready(
    rex: Rex,
    sess: str,
    block: str,
    prompt: str | None,
    timeout: float = 20.0,
    replayed: int = 0,
) -> bool:
    """Wait until a new block's shell is waiting for input.

    With ``prompt`` (a regex), its last three lines after the replay must
    match it.
    Otherwise the screen must stop changing for about a second after
    something follows the ``replayed`` lines of scrollback — the prompt,
    whatever it looks like (the replay alone, shown while a slow shell
    starts, is not a prompt).
    """
    pat = re.compile(prompt) if prompt else None
    end = time.time() + timeout
    last, stable = None, 0
    while time.time() < end:
        text = rex.capture(sess, block, unwrap=True)
        if text is not None:
            new = strip_ansi(text).rstrip("\n").splitlines()[replayed:]
            if pat:
                if new and pat.search("\n".join(new[-3:])):
                    return True
            else:
                stable = stable + 1 if text == last and new else 0
                if stable >= 3:
                    return True
                last = text
        time.sleep(0.35)
    return False


def build_session(
    rex: Rex,
    name: str,
    entries: list[dict],
    archive: Path,
    shell: str,
    prompt: str | None = None,
) -> dict:
    """Create one Rex session mirroring an archived tmux session.

    Returns:
        A report: pane and block counts, how many commands were typed, and
        the panes whose prompt never appeared (nothing typed there).
    """
    panes = {e["pane_id"]: e for e in entries}
    windows: dict[str, list[dict]] = {}
    for e in entries:
        windows.setdefault(e["window_index"], []).append(e)
    blocks: dict[str, str] = {}
    for n, (_, wpanes) in enumerate(sorted(windows.items(), key=lambda w: int(w[0]))):
        layout = parse_layout(wpanes[0]["window_layout"])
        first = panes[layout.first_pane()]
        wname = wpanes[0]["window_name"]
        wlabel = None if NOISE_WINDOW.match(wname) else wname[:128]
        if n == 0:
            res = rex(
                "new",
                name,
                *(["--window", wlabel] if wlabel else []),
                "--json",
                *shell_start(first, archive, shell, rex.server is None),
            )
            anchor = res["initial_windows"][0]["block_ids"][0]
        else:
            res = rex(
                "window",
                "new",
                "-s",
                name,
                "--focus=false",
                "--json",
                *shell_start(first, archive, shell, rex.server is None),
            )
            anchor = res["block_ids"][0]
            if wlabel:
                rex("window", "rename", "-s", name, res["window_id"], wlabel)
        if lab := block_label(first):
            rex("block", "rename", "-s", name, anchor, lab)
        _split(rex, name, layout, anchor, panes, archive, shell, blocks)
    report = {
        "session": name,
        "panes": len(entries),
        "blocks": len(blocks),
        "typed": 0,
        "prompt_timeouts": [],
    }
    typed: dict[str, dict] = {}
    for pane_id, bid in blocks.items():
        cmd = pending_command(panes[pane_id])
        if not cmd:
            continue
        if rex.plan:
            rex.printed.append(f"# then type at {pane_id}: {quote(cmd)}")
            report["typed"] += 1
            continue
        lines = _replayed(archive, panes[pane_id])
        if lines is None or not wait_ready(rex, name, bid, prompt, replayed=lines):
            report["prompt_timeouts"].append(panes[pane_id]["key"])
            continue
        rex("send", "-s", name, "-b", bid, quote(cmd))
        report["typed"] += 1
        typed[panes[pane_id]["key"]] = {
            "block": bid,
            "command": cmd,
            "line": _typed_line(rex, name, bid, cmd),
        }
    if not rex.plan:
        (archive / record_name(name)).write_text(
            json.dumps(
                {"session": name, "server": rex.server, "panes": typed}, indent=1
            )
        )
    return report


def record_name(session: str) -> str:
    """File (in the archive) recording what build typed for ``session``.

    A hash of the name keeps distinct names apart after sanitizing.
    """
    import hashlib

    digest = hashlib.sha1(session.encode()).hexdigest()[:8]
    return f"built-{re.sub(r'[^A-Za-z0-9_.-]', '_', session)}-{digest}.json"


def _typed_line(rex: Rex, sess: str, block: str, cmd: str, timeout: float = 5.0) -> str:
    """The block's last line once the quoted command shows up on it."""
    q, end, line = quote(cmd), time.time() + timeout, ""
    while time.time() < end:
        line = last_line(rex, sess, block)
        if q in line:
            return line
        time.sleep(0.2)
    return line


def last_line(rex: Rex, sess: str, block: str) -> str:
    """A block's last non-blank line, soft-wrapped lines joined."""
    r = subprocess.run(
        rex.argv("capture", "-s", sess, "-b", block, "--trim", "--unwrap"),
        capture_output=True,
        text=True,
    )
    lines = [x for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    return lines[-1] if lines else ""


def build(
    archive: Path,
    entries: list[dict],
    sessions: list[str] | None,
    plan: bool,
    server: str | None,
    prompt: str | None,
    rex_bin: str = "rex",
) -> dict:
    """Rebuild the archived tmux sessions in Rex.

    Args:
        archive: Archive directory (its ``panes/`` tails are replayed).
        entries: The archive's pane entries.
        sessions: tmux sessions to rebuild; all in the archive when None.
        plan: Only print the rex commands.
        server: Rex server (``rex -S``); the tails must be readable on the
            machine that server runs on.
        prompt: Optional regex that marks a ready shell prompt.
        rex_bin: The rex executable.

    Returns:
        ``{"ran": True, "ok": ..., "sessions": [...]}``; ``ok`` needs every
        pane rebuilt and every command typed.

    Raises:
        RuntimeError: Missing sessions, a Rex session with the same name, or
            an unusable rex CLI.
    """
    by_sess: dict[str, list[dict]] = {}
    for e in entries:
        by_sess.setdefault(e["session_name"], []).append(e)
    wanted = sessions or list(by_sess)
    missing = [s for s in wanted if s not in by_sess]
    if missing:
        raise RuntimeError(f"not in the archive: {', '.join(missing)}")
    rex = Rex(plan=plan, server=server, rex=rex_bin)
    if not plan:
        check_rex(rex)
        clash = [s for s in wanted if s in existing_sessions(rex)]
        if clash:
            raise RuntimeError(
                f"Rex already has session(s) named {', '.join(clash)};"
                " rename or close them first"
            )
    shell = os.environ.get("SHELL") or "/bin/sh"
    reports = [
        build_session(rex, s, by_sess[s], archive, shell, prompt) for s in wanted
    ]
    ok = all(r["blocks"] == r["panes"] and not r["prompt_timeouts"] for r in reports)
    return {
        "ran": True,
        "ok": ok,
        "sessions": reports,
        "plan": rex.printed if plan else None,
    }
