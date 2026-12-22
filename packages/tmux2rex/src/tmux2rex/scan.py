"""``tmux2rex scan``: read tmux into an archive. Never sends input to tmux.

The archive holds ``inventory.json`` (one entry per pane: place, layout,
folder, what runs there, and the agent session to resume) and, under
``panes/``, each pane's full scrollback with colors plus the tail that a
rebuild replays. Scrollback can contain secrets: the archive stays local.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from tmux2rex import agents, pimatch
from tmux2rex.config import Config
from tmux2rex.procs import (
    ProcessTable,
    capture,
    capture_screen,
    exact_argv,
    list_panes,
    on_terminal,
    strip_ansi,
    tail,
)

SHELLS = {"zsh", "bash", "sh", "fish", "dash", "ksh", "tcsh", "nu", "login"}


def _norm(line: str) -> str:
    """A line with digits blanked, so clock-bearing prompts compare equal."""
    return re.sub(r"\d", "0", strip_ansi(line).replace("\xa0", " ")).strip()


def prompt_only(plain: str) -> bool:
    """True if the scrollback holds nothing but repeats of the idle prompt.

    The current prompt is whatever ends the scrollback (its last one or
    two non-blank lines). If the scrollback is that block repeated, digits
    aside, nothing but empty prompts was ever printed. A multi-line block
    must repeat at least once, so a single command and its output are never
    mistaken for a prompt. Works for any prompt; anything else (a command,
    its output, a banner) keeps the pane's scrollback.
    """
    lines = [_norm(x) for x in plain.splitlines()]
    lines = [x for x in lines if x]
    if not lines:
        return True
    # Up to two-line prompts: a longer repeated block could be a command and
    # its output run again, which must not be thrown away.
    for k in range(1, 3):
        if k > 1 and len(lines) <= k:
            break
        block = lines[-k:]
        # The block's first line must not be its last line with something
        # typed after it (`$ touch x` then `$`): that is a command, repeated.
        if k == 2 and block[0] != block[1] and block[0].startswith(block[1]):
            continue
        # The scrollback must be the block repeated, in order (a partial
        # block may start it, as the first prompt can be cut off).
        rev = lines[::-1]
        if all(x == block[::-1][i % k] for i, x in enumerate(rev)):
            return True
    return False


def _foreground(p: dict, procs: ProcessTable, pids: list[int]) -> list[int]:
    """Pids of the pane's foreground job (on top of its shell, or in its place).

    The terminal's foreground process group decides, so a background job
    (``sleep 999 &``) is never taken for the pane's program.
    """
    root = int(p["pane_pid"])
    argv = procs.cmd.get(root, "").split()
    # An interactive shell has only options (`-zsh`, `zsh -l`); a shell
    # given a script or `-c CMD` is itself the pane's program.
    root_is_shell = not argv or (
        Path(argv[0]).name.lstrip("-") in SHELLS
        and all(w.startswith("-") for w in argv[1:])
    )
    top = [x for x in (pids[1:] if root_is_shell else pids) if x in procs.cmd]
    fg_group = procs.tpgid.get(root, -1)
    if fg_group > 0 and procs.pgid:
        top = [x for x in top if procs.pgid.get(x) == fg_group]
    return top


def _agent(
    p: dict, procs: ProcessTable, pids: list[int]
) -> tuple[str | None, int | None, list[str]]:
    """The pane's agent (shallowest agent process) and any nested ones."""
    root = int(p["pane_pid"])
    found = sorted(
        (procs.depth(x, root), x, k)
        for x in pids
        if (k := agents.classify(procs.cmd.get(x, "")))
    )
    if not found:
        return None, None, []
    kind, pid = found[0][2], found[0][1]
    if kind == "codex":
        # The node launcher and its native binary are one agent; the native
        # binary is the process that holds rollout files open.
        native = [
            f[1]
            for f in found
            if f[2] == "codex" and Path(procs.cmd[f[1]].split()[0]).name != "node"
        ]
        pid = native[0] if native else pid
        same = {pid, procs.parent.get(pid, -1), found[0][1]}
    else:
        same = {pid}
    nested = [procs.cmd[f[1]][:100] for f in found if f[1] not in same]
    return kind, pid, nested


def describe(root: int, procs: ProcessTable, cfg: Config) -> dict:
    """What runs in a terminal whose shell (or program) is ``root``.

    Returns:
        The entry fields that name the foreground job, the agent and the
        agent session (``error`` set when the session cannot be found).
    """
    pids = [root] + procs.descendants(root)  # `exec claude` replaces the shell
    p = {"pane_pid": str(root)}
    fg_pids = _foreground(p, procs, pids)
    # The agent is the foreground job's (or one under it, as with Codex's
    # launcher). Only when the shell itself is in front does a suspended
    # agent count, so it can still be resumed.
    scope = (
        list(dict.fromkeys(x for f in fg_pids for x in [f, *procs.descendants(f)]))
        if fg_pids
        else pids
    )
    kind, apid, nested = _agent(p, procs, scope)
    fg = [procs.cmd[x] for x in fg_pids]
    e = {
        "agent": kind,
        "agent_pid": apid,
        "processes": fg[:6],
        # The first program's real argv (ps loses quoting); None if unreadable.
        # A pipeline (several jobs started by the shell), or a process
        # whose input or output is redirected, cannot be rebuilt from
        # its argv: shown, never run.
        "program_argv": (
            exact_argv(fg_pids[0])
            if fg_pids
            and not kind
            and sum(procs.parent.get(x) == root for x in fg_pids) <= 1
            and on_terminal(fg_pids[0]) is True
            else None
        ),
        "agent_cmdline": procs.cmd.get(apid) if apid else None,
        # The launch command's real argv, for its permission flags.
        "agent_argv": (exact_argv(fg_pids[0]) if fg_pids and kind else None),
        "nested_agents": nested,
        "session_id": None,
        "name": None,
        "resume": None,
        "agent_home": None,
        "agent_cwd": None,
    }
    if kind == "claude" and apid:
        rec = agents.claude_session(apid, cfg)
        if rec is None:
            e["error"] = "no live-session record for this claude process"
        elif rec.get("kind") not in (None, "interactive"):
            e["error"] = f"claude record kind={rec.get('kind')}"
        else:
            e.update(
                session_id=rec.get("sessionId"),
                name=rec.get("name"),
                agent_home=rec["_home"],
                agent_cwd=rec.get("cwd"),
                agent_started=rec.get("startedAt"),
            )
    elif kind == "codex" and apid:
        rec = agents.codex_session(apid)
        if "error" in rec:
            e["error"] = rec["error"]
        else:
            e.update(
                session_id=rec["session_id"],
                agent_home=rec["home"],
                rollout=rec["rollout"],
                name=rec["name"],
                agent_cwd=rec["cwd"],
                match="tui holds rollout",
            )
    return e


def add_resume(entries: list[dict], procs: ProcessTable, cfg: Config) -> None:
    """Find Pi sessions and Codex sessions held by background servers, then
    set each agent entry's ``resume`` command (entries need
    ``pane_current_path``)."""
    agents.assign_daemon_threads(entries, procs)
    pimatch.assign_sessions(entries)
    for e in entries:
        if e["agent"] and e["session_id"] and not e["resume"]:
            e["resume"] = agents.resume_cmd(
                e["agent"],
                e["agent_cwd"] or e["pane_current_path"],
                e["session_id"],
                e["agent_home"],
                # Without the exact argv the flags cannot be told from a
                # prompt's words, so none are kept (the cautious direction).
                e.get("agent_argv") or [],
                cfg,
            )


def scan(out_dir: Path, cfg: Config, sessions: set[str] | None = None) -> list[dict]:
    """Inventory tmux panes into ``out_dir``.

    Args:
        out_dir: Archive directory (created).
        cfg: Settings (accounts, tail length).
        sessions: Only these tmux sessions; all when None or empty.

    Returns:
        The inventory entries, also written to ``out_dir/inventory.json``.

    Raises:
        RuntimeError: If tmux is not available or a named session is missing.
    """
    panes = list_panes()
    if sessions:
        missing = sessions - {p["session_name"] for p in panes}
        if missing:
            raise RuntimeError(f"no such tmux session(s): {', '.join(sorted(missing))}")
        panes = [p for p in panes if p["session_name"] in sessions]
    (out_dir / "panes").mkdir(parents=True, exist_ok=True)
    procs = ProcessTable.read()
    entries = []
    for p in panes:
        # The pane id keeps keys unique even when sanitized names collide.
        key = f"{p['session_name']}__w{p['window_index']}__p{p['pane_index']}"
        key = re.sub(r"[^A-Za-z0-9_.-]", "_", key) + "__" + p["pane_id"].lstrip("%")
        colored = capture(p["pane_id"], colors=True)
        plain = capture(p["pane_id"], colors=False)
        e = {
            **p,
            "title": p.get("pane_title"),
            "key": key,
            **describe(int(p["pane_pid"]), procs, cfg),
            "scrollback_lines": len(plain.splitlines()),
        }
        kind, fg = e["agent"], e["processes"]
        if kind in ("codex", "pi") and not e["session_id"]:
            e["screen"] = capture_screen(p["pane_id"])  # to place its thread
        idle = not kind and not fg
        e["prompt_only"] = idle and prompt_only(plain)
        replay = [] if e["prompt_only"] else tail(colored, cfg.tail_lines)
        e["tail_plain"] = [] if e["prompt_only"] else tail(plain, cfg.tail_lines)
        (out_dir / "panes" / f"{key}.full.ansi").write_text(colored)
        (out_dir / "panes" / f"{key}.tail.ansi").write_text(
            "\n".join(replay) + "\n" if replay else ""
        )
        if idle and not e["prompt_only"]:
            hint = agents.scrollback_hint(e["tail_plain"], p["pane_current_path"], cfg)
            if hint:
                e.update(resume=hint, from_scrollback=True)
        entries.append(e)
    add_resume(entries, procs, cfg)
    for e in entries:
        e.pop("screen", None)  # only for placing sessions
    (out_dir / "inventory.json").write_text(
        json.dumps(
            {
                "version": 1,
                "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "panes": entries,
            },
            indent=1,
        )
    )
    return entries


def load_inventory(archive: Path) -> list[dict]:
    """The pane entries of an archive (also accepts the old list format)."""
    data = json.loads((archive / "inventory.json").read_text())
    return data["panes"] if isinstance(data, dict) else data
