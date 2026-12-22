"""rexsnap: layout planning, safety checks, and a real save/crash/restore.

The end-to-end tests run a throwaway Rex server on its own socket and state
dir, so nothing the user runs is touched. They need a rex build that saves
sessions (``rex server run --restore``); set REXSNAP_TEST_REX to its path if
the rex on PATH is older.
"""

from __future__ import annotations

import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from tmux2rex.build import Rex
from tmux2rex.config import DEFAULT_PROMPT, Config, load
from tmux2rex.procs import ProcessTable
from tmux2rex.rexsnap import (
    _named,
    idle_shell,
    leaves,
    restore,
    save,
    shell_pid,
    split_plan,
    with_prompt,
)


def _leaf(b: str) -> dict:
    return {"block_id": b}


def _split(direction: str, ratio: float, before: dict, after: dict) -> dict:
    return {
        "split": {
            "direction": direction,
            "ratio": ratio,
            "before": before,
            "after": after,
        }
    }


class TestPlan:
    def test_single_pane_needs_no_splits(self):
        assert split_plan(_leaf("a")) == []

    def test_side_by_side(self):
        tree = _split("horizontal", 0.7, _leaf("a"), _leaf("b"))
        assert split_plan(tree) == [("a", "b", "right", 30)]

    def test_nested_splits_split_inside_their_cell(self):
        # a | (b over c)
        tree = _split(
            "horizontal",
            0.5,
            _leaf("a"),
            _split("vertical", 0.25, _leaf("b"), _leaf("c")),
        )
        assert leaves(tree) == ["a", "b", "c"]
        assert split_plan(tree) == [("a", "b", "right", 50), ("b", "c", "below", 75)]

    def test_left_subtree_is_split_after_the_top_split(self):
        # (a over b) | c: c is split off a first, then b off a.
        tree = _split(
            "horizontal",
            0.6,
            _split("vertical", 0.5, _leaf("a"), _leaf("b")),
            _leaf("c"),
        )
        assert split_plan(tree) == [("a", "c", "right", 40), ("a", "b", "below", 50)]

    def test_percent_stays_in_range(self):
        tree = _split("horizontal", 0.999, _leaf("a"), _leaf("b"))
        assert split_plan(tree) == [("a", "b", "right", 1)]


class TestChecks:
    def test_idle_shell(self):
        login = [{"pid": 1, "name": "login"}]
        shell = subprocess.Popen(["/bin/sh", "-s"], stdin=subprocess.PIPE)
        script = subprocess.Popen(["/bin/sh", "-c", "sleep 30"])
        try:
            fg = {"name": "sh", "pid": shell.pid}
            assert idle_shell({"foreground": fg, "ancestors": login})
            # `bash script.sh` started from the pane's zsh is a program.
            nested = [{"pid": 2, "name": "zsh"}, *login]
            assert not idle_shell({"foreground": fg, "ancestors": nested})
            # So is a top-level shell given a script (`exec sh -c ...`).
            fg = {"name": "sh", "pid": script.pid}
            assert not idle_shell({"foreground": fg, "ancestors": login})
        finally:
            shell.kill()
            script.kill()
        assert not idle_shell({"foreground": {"name": "claude"}})
        assert not idle_shell(None)

    def test_shell_under_macos_login(self):
        procs = ProcessTable({10: [11]}, {10: "login", 11: "-zsh"}, {11: 10})
        proc = {"child": {"pid": 10, "name": "login"}}
        assert shell_pid(proc, procs) == 11

    def test_shell_without_login(self):
        procs = ProcessTable({}, {20: "-zsh"}, {})
        assert shell_pid({"child": {"pid": 20, "name": "zsh"}}, procs) == 20

    def test_made_up_labels_are_not_copied(self):
        assert not _named("Window 43fc8181")
        assert not _named("shell")
        assert not _named(None)
        assert _named("second")

    def test_restore_refuses_a_remote_server(self):
        with pytest.raises(RuntimeError, match="this machine"):
            restore(Rex(server="https://far.example"), {"sessions": []}, Config())


class TestPrompt:
    RESUME = "cd /w && env -u CLAUDE_CONFIG_DIR claude --resume abc"

    def _block(self, agent: str = "claude", cmd: str = RESUME) -> dict:
        return {"agent": agent, "resume": cmd, "command": cmd}

    def test_resumed_agents_get_the_message_last(self):
        cmd = with_prompt(self._block(), "it's back; restart watches")
        assert shlex.split(cmd)[-2:] == ["--", "it's back; restart watches"]
        codex = "cd /w && env -u CODEX_HOME codex resume 019a"
        # Always quoted: zsh would expand a bare `=ls` to /bin/ls.
        assert with_prompt(self._block("codex", codex), "=ls") == codex + " -- '=ls'"

    def test_other_commands_are_unchanged(self):
        assert with_prompt(self._block(), "") == self.RESUME
        program = {"agent": None, "resume": None, "command": "cd /w && sleep 9"}
        assert with_prompt(program, "hi") == "cd /w && sleep 9"
        note = "# claude was running here, but it cannot be resumed: no id"
        unresumable = {"agent": "claude", "resume": None, "command": note}
        assert with_prompt(unresumable, "hi") == note

    def test_config_sets_or_turns_off_the_message(self, tmp_path):
        assert Config().restore_prompt == DEFAULT_PROMPT
        # The documented example is a valid config.
        from tmux2rex import config

        example = config.__doc__.split("::")[1].split('"""')[0]
        f = tmp_path / "example.toml"
        f.write_text("\n".join(x[4:] for x in example.splitlines()))
        assert load(f).restore_prompt.startswith("You were resumed")
        f = tmp_path / "c.toml"
        f.write_text('restore_prompt = ""\n')
        assert load(f).restore_prompt == ""
        f.write_text('restore_prompt = "  pick up where you left off  "\n')
        assert load(f).restore_prompt == "pick up where you left off"
        f.write_text('restore_prompt = "two\\nlines"\n')
        with pytest.raises(ValueError, match="one line"):
            load(f)

    def test_a_message_that_would_press_keys_is_refused(self):
        # Checked before the server is touched: a newline would press Enter.
        with pytest.raises(ValueError, match="one line"):
            restore(Rex(server="unix:///nonexistent"), {}, Config(), prompt="a\nb")
        with pytest.raises(ValueError, match="one line"):
            restore(Rex(server="unix:///nonexistent"), {}, Config(), prompt="\n")
        with pytest.raises(ValueError, match="one word"):
            restore(Rex(server="unix:///nonexistent"), {}, Config(), prompt=" mcp ")
        with pytest.raises(ValueError, match="'!'"):
            restore(Rex(server="unix:///nonexistent"), {}, Config(), prompt="hi!")


def _rex_bin() -> str | None:
    """A rex executable whose server saves and restores sessions."""
    for cand in (os.environ.get("REXSNAP_TEST_REX"), shutil.which("rex")):
        if not cand:
            continue
        r = subprocess.run(
            [cand, "server", "run", "--help"], capture_output=True, text=True
        )
        if "--restore" in r.stdout:
            return cand
    return None


REX = _rex_bin() or ""
e2e = pytest.mark.skipif(not REX, reason="needs a rex that restores sessions")


def _wait(pred, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.3)
    return False


class Sandbox:
    """A throwaway Rex server on a short /tmp path (socket paths are limited
    to about 104 bytes)."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="rxs", dir="/tmp")).resolve()
        self.server = f"unix://{self.dir}/rex.sock"
        self.state = str(self.dir / "state")
        self.rex = Rex(server=self.server, rex=REX, autostart=False)

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [REX, "-S", self.server, "--autostart=false", *args],
            capture_output=True,
            text=True,
            check=check,
        )

    def start(self, *extra: str) -> None:
        subprocess.run(
            [REX, "-S", self.server, "server", "start", "--state-dir", self.state,
             *extra],
            check=True,
            capture_output=True,
        )
        assert _wait(lambda: self.run("ls", check=False).returncode == 0)

    def crash(self) -> None:
        out = self.run("server", "status").stdout
        m = re.search(r"pid: (\d+)", out)
        assert m, out
        pid = int(m.group(1))
        os.kill(pid, signal.SIGKILL)
        assert _wait(lambda: self.run("ls", check=False).returncode != 0)

    def foreground(self, sess: str, block: str) -> str:
        r = self.run("block", "call", "-s", sess, "-b", block, "process", check=False)
        if r.returncode:
            return ""
        return (json.loads(r.stdout).get("foreground") or {}).get("name", "")

    def close(self) -> None:
        subprocess.run(
            [REX, "-S", self.server, "server", "stop", "--discard", "--state-dir",
             self.state],
            capture_output=True,
        )
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.delenv("REX_SESSION", raising=False)
    monkeypatch.delenv("REX_BLOCK", raising=False)
    sb = Sandbox()
    from tmux2rex import rexsnap

    monkeypatch.setattr(rexsnap, "STATE_DIR", sb.dir / "snaps")
    monkeypatch.setenv("REX_SERVER", sb.server)
    sb.start()
    yield sb
    sb.close()


def _setup(sb: Sandbox) -> tuple[str, str, str]:
    """Session ``snap`` with a running program beside an idle shell."""
    work = sb.dir / "work dir"
    work.mkdir()
    res = json.loads(
        sb.run("new", "snap", "-c", str(work), "--window", "main", "--json").stdout
    )
    a = res["initial_windows"][0]["block_ids"][0]
    b = json.loads(
        sb.run(
            "split", "-s", "snap", "-b", a, "-c", str(work), "--ratio", "30",
            "--focus=false", "--json",
        ).stdout
    )["block_ids"][0]
    # A command line no other test has, also when tests run side by side.
    marker = f"sleep {random.randrange(10**6, 10**8)}"
    assert _wait(lambda: sb.foreground("snap", a) in ("sh", "zsh", "bash"))
    sb.run("send", "-s", "snap", "-b", a, marker + "\r")
    assert _wait(lambda: sb.foreground("snap", a) == "sleep")
    return a, b, marker


@e2e
def test_save_crash_restore(sandbox):
    sb = sandbox
    a, b, marker = _setup(sb)
    path, snap = save(sb.rex, Config(), sb.dir / "snap.json")
    blocks = {x["block_id"]: x for x in snap["sessions"][0]["blocks"]}
    assert blocks[a]["exact"] and blocks[a]["command"].endswith(marker)
    assert not blocks[b]["command"]

    # Nothing was lost yet: restore must leave the running program alone.
    res = restore(sb.rex, snap, Config())
    assert not res["started"] and "busy" in res["skipped"][0]["why"]

    sb.crash()
    sb.start()
    # A scheduled save after the crash must not hide the snapshot that
    # knows the agents.
    from tmux2rex import rexsnap

    rexsnap.STATE_DIR.mkdir(parents=True, exist_ok=True)
    before = rexsnap.STATE_DIR / "snap-20260101-000000.json"
    before.write_text(path.read_text())
    save(sb.rex, Config(), rexsnap.STATE_DIR / "snap-20260101-000100.json")
    assert rexsnap.latest(sb.rex) == before

    # --queue leaves the command, quoted and not run, at the pane's prompt.
    queued = restore(sb.rex, json.loads(path.read_text()), Config(), queue=True)
    assert [x["block"] for x in queued["started"]] == [a]
    assert _wait(lambda: f"'cd " in sb.run("capture", "-s", "snap", "-b", a).stdout)
    assert marker in sb.run("capture", "-s", "snap", "-b", a).stdout
    time.sleep(1)
    assert sb.foreground("snap", a) in ("sh", "zsh", "bash")

    # A plain restore then runs it (the queued line is cleared first).
    res = restore(sb.rex, json.loads(path.read_text()), Config())
    assert [x["block"] for x in res["started"]] == [a], res["skipped"]
    assert _wait(lambda: sb.foreground("snap", a) == "sleep")
    assert sb.foreground("snap", b) in ("sh", "zsh", "bash")


@e2e
def test_restore_sends_the_first_message(sandbox):
    """A resumed agent gets the message as its last argument, quoting intact."""
    sb = sandbox
    a, b, _ = _setup(sb)
    _, snap = save(sb.rex, Config(), sb.dir / "snap.json")
    seen = sb.dir / "args.txt"
    agent = sb.dir / "fake agent"
    agent.write_text(
        '#!/bin/sh\nfor x in "$@"; do echo "[$x]"; done > '
        + shlex.quote(str(seen))
        + "\nexec sleep 300\n"
    )
    agent.chmod(0o755)
    sid = str(uuid.uuid4())
    cmd = f"cd {shlex.quote(str(sb.dir))} && {shlex.quote(str(agent))} --resume {sid}"
    blk = next(x for x in snap["sessions"][0]["blocks"] if x["block_id"] == a)
    blk.update(agent="claude", session_id=sid, resume=cmd, command=cmd, exact=True)
    sb.crash()
    sb.start()

    msg = "Rex crashed; it's back. Restart your watches & monitors."
    # Queued lines leave the message out, so deleting their quotes runs them.
    queued = restore(sb.rex, snap, Config(restore_prompt=msg), queue=True)
    assert queued["prompt"] == "" and queued["started"][0]["command"] == cmd
    res = restore(sb.rex, snap, Config(restore_prompt=msg))
    assert [x["block"] for x in res["started"]] == [a], res["skipped"]
    assert res["prompt"] == msg
    assert _wait(lambda: seen.exists() and seen.read_text().count("[") == 4)
    lines = seen.read_text().splitlines()
    assert lines == ["[--resume]", f"[{sid}]", "[--]", f"[{msg}]"]
    assert sb.foreground("snap", b) in ("sh", "zsh", "bash")


@e2e
def test_restore_rebuilds_a_lost_session(sandbox):
    sb = sandbox
    a, b, marker = _setup(sb)
    sb.run("block", "rename", "-s", "snap", b, "notes")
    path, snap = save(sb.rex, Config(), sb.dir / "snap.json")
    sb.crash()
    sb.start("--restore=false")
    assert "snap" not in sb.run("ls").stdout

    plan = restore(sb.rex, snap, Config(), dry_run=True)
    assert plan["rebuilt"] == ["snap"] and len(plan["started"]) == 1
    assert "snap" not in sb.run("ls").stdout

    # Queue first: the rebuilt session is remembered, so a plain restore
    # afterwards finds it and runs the queued command.
    res = restore(sb.rex, snap, Config(), queue=True)
    assert res["rebuilt"] == ["snap"] and len(res["started"]) == 1
    res = restore(sb.rex, snap, Config())
    assert not res["rebuilt"] and len(res["started"]) == 1, res["skipped"]
    view = json.loads(sb.run("session", "inspect", "snap", "--json").stdout)
    (win,) = view["windows"]
    assert win["label"] == "main"
    tiled = [layer for layer in win["layers"] if layer["kind"] == "tiled"][0]
    split = tiled["layout"]["split"]
    assert split["direction"] == "horizontal" and round(split["ratio"], 2) == 0.7
    labels = {x["block_id"]: x["label"] for x in tiled["blocks"]}
    new_a, new_b = split["before"]["block_id"], split["after"]["block_id"]
    assert labels[new_b] == "notes"
    assert _wait(lambda: sb.foreground("snap", new_a) == "sleep")

    # Restoring again finds the session by name and starts nothing twice.
    again = restore(sb.rex, snap, Config())
    assert not again["started"] and not again["rebuilt"]


@e2e
def test_restore_refuses_another_machines_snapshot(sandbox):
    path, snap = save(sandbox.rex, Config(), sandbox.dir / "snap.json")
    with pytest.raises(RuntimeError, match="elsewhere"):
        restore(sandbox.rex, {**snap, "host": "elsewhere"}, Config())
    with pytest.raises(RuntimeError, match="other.sock"):
        restore(sandbox.rex, {**snap, "server": "unix:///tmp/other.sock"}, Config())


@e2e
def test_only_one_restore_at_a_time(sandbox, monkeypatch, tmp_path):
    import fcntl

    from tmux2rex import rexsnap

    monkeypatch.setattr(rexsnap, "STATE_DIR", tmp_path)
    path, snap = save(sandbox.rex, Config(), sandbox.dir / "snap.json")
    with (tmp_path / ".restore.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(RuntimeError, match="another rexsnap restore"):
            restore(sandbox.rex, snap, Config())
    assert restore(sandbox.rex, snap, Config())["ran"]


def test_save_never_starts_a_server(tmp_path):
    from tmux2rex.snapcli import main

    sock = Path(tempfile.mkdtemp(prefix="rxn", dir="/tmp")) / "none.sock"
    code = main(["--server", f"unix://{sock}", "--rex", REX or "rex", "save",
                 "--out", str(tmp_path / "s.json")])
    assert code == 2 and not sock.exists()


def test_prune_keeps_the_last_snapshot_of_each_server_start(monkeypatch, tmp_path):
    from tmux2rex import rexsnap

    monkeypatch.setattr(rexsnap, "STATE_DIR", tmp_path)
    monkeypatch.setattr(rexsnap, "KEEP", 3)
    for i in range(8):
        inst = "old" if i < 4 else "new"
        (tmp_path / f"snap-2026010{i}-000000.json").write_text(
            json.dumps({"host": "h", "server": "s", "instance": inst})
        )
    rexsnap.prune()
    left = sorted(p.name for p in tmp_path.glob("snap-*.json"))
    # The newest three, and the last one taken before the restart.
    assert left == [f"snap-2026010{i}-000000.json" for i in (3, 5, 6, 7)]



@e2e
def test_snapshot_menu_merges_repeats_and_takes_short_names(sandbox, capsys):
    import io

    from tmux2rex import rexsnap, snappick, snapcli

    sb = sandbox
    a, b, marker = _setup(sb)
    d = rexsnap.STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    save(sb.rex, Config(), d / "snap-20261221-185000.json")
    save(sb.rex, Config(), d / "snap-20261221-185735.json")  # a repeat
    sb.crash()
    sb.start()
    save(sb.rex, Config(), d / "snap-20261222-081325.json")  # agents gone

    found = snappick.entries(sb.rex)
    assert [len(e.paths) for e in found] == [1, 2]
    new, old = found
    assert not new.before_restart and old.before_restart
    assert old.default and not new.default
    assert old.resumable == 1 and new.resumable == 0
    assert old.path.name == "snap-20261221-185735.json"

    assert snappick.resolve(sb.rex, "2") == old.path
    assert snappick.resolve(sb.rex, "1222-0813") == new.path
    with pytest.raises(RuntimeError, match="2 snapshots match"):
        snappick.resolve(sb.rex, "1221-18")
    with pytest.raises(RuntimeError, match="1 to 2"):
        snappick.resolve(sb.rex, "7")

    out = io.StringIO()
    assert snappick.choose(sb.rex, io.StringIO("\n"), out) == old.path
    assert "Enter = 2" in out.getvalue() and "(2 saves)" in out.getvalue()
    assert snappick.choose(sb.rex, io.StringIO("1\n"), out) == new.path
    assert snappick.choose(sb.rex, io.StringIO("q\n"), out) is None
    with pytest.raises(RuntimeError, match="not one of"):
        snappick.choose(sb.rex, io.StringIO("9\n"), out)

    capsys.readouterr()
    assert snapcli.main(["--server", sb.server, "--rex", REX, "list"]) == 0
    listed = capsys.readouterr().out
    assert "*  2" in listed and "before restart" in listed
    # A number works for restore too (a dry run: nothing is typed).
    code = snapcli.main(
        ["--server", sb.server, "--rex", REX, "--json", "restore", "2", "--dry-run"]
    )
    res = json.loads(capsys.readouterr().out)
    assert code == 0 and res["snapshot"] == str(old.path)
    assert [x["block"] for x in res["started"]] == [a]


@e2e
def test_restore_menu_in_a_real_terminal(sandbox):
    """The menu and the go-ahead question, answered by keys in a Rex pane."""
    import sys

    from tmux2rex import rexsnap

    sb = sandbox
    a, b, marker = _setup(sb)
    d = rexsnap.STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    save(sb.rex, Config(), d / "snap-20261221-185735.json")
    sb.crash()
    sb.start()

    def screen() -> str:
        return sb.run("capture", "-s", "snap", "-b", b).stdout

    cli = shlex.join(
        [sys.executable, "-m", "tmux2rex.snapcli", "--rex", REX, "restore", "--queue"]
    )
    env = f"REXSNAP_STATE_DIR={shlex.quote(str(d))} REX_SERVER={shlex.quote(sb.server)}"
    assert _wait(lambda: sb.foreground("snap", b) in ("sh", "zsh", "bash"))
    sb.run("send", "-s", "snap", "-b", b, f"{env} {cli}\r")
    assert _wait(lambda: "restore which? [Enter = 1" in screen()), screen()
    sb.run("send", "-s", "snap", "-b", b, "\r")
    assert _wait(lambda: "go ahead? [y/N]" in screen()), screen()
    assert "would queue" in screen()
    sb.run("send", "-s", "snap", "-b", b, "y\r")
    assert _wait(lambda: marker in sb.run("capture", "-s", "snap", "-b", a).stdout)
    assert _wait(lambda: "queued snap/" in screen()), screen()


@e2e
def test_restore_starts_only_the_approved_panes(sandbox):
    sb = sandbox
    a, b, marker = _setup(sb)
    _, snap = save(sb.rex, Config(), sb.dir / "snap.json")
    sb.crash()
    sb.start()
    res = restore(sb.rex, snap, Config(), panes=set())
    assert not res["started"]
    assert res["skipped"][0]["why"] == "not in the plan you approved"
    assert sb.foreground("snap", a) in ("sh", "zsh", "bash")


def test_a_range_across_midnight_shows_both_dates():
    from tmux2rex.snappick import Entry, table

    e = Entry(
        paths=[Path("a"), Path("b")],
        first="2026-12-21T23:55:00-0500",
        last="2026-12-22T00:05:00-0500",
    )
    assert "Dec 21 23:55-Dec 22 00:05 (2 saves)" in table([(1, e)])[1]
    e.last = "2026-12-21T23:59:00-0500"
    assert "Dec 21 23:55-23:59 (2 saves)" in table([(1, e)])[1]


def test_a_snapshot_path_needs_no_state_folder(tmp_path):
    from tmux2rex.snappick import resolve

    f = tmp_path / "backup.json"
    f.write_text("{}")
    # Resolved without asking any server or reading the state folder.
    assert resolve(Rex(server="unix:///nonexistent"), str(f)) == f


@e2e
def test_a_title_counts_only_from_the_program_that_set_it(sandbox):
    from tmux2rex.rexsnap import block_title

    sb = sandbox
    a, b, marker = _setup(sb)
    r = json.loads(sb.run("block", "call", "-s", "snap", "-b", b, "title").stdout)
    owner = (r.get("owner") or {}).get("pid")
    assert owner and r.get("title")
    assert block_title(sb.rex, "snap", b, owner) == r["title"]
    # Set by another process (an earlier program in the pane): not counted.
    assert block_title(sb.rex, "snap", b, owner + 1) is None
    assert block_title(sb.rex, "snap", b, None) is None


@e2e
def test_block_screen_is_the_visible_rows_only(sandbox):
    from tmux2rex.rexsnap import block_screen

    sb = sandbox
    a, b, marker = _setup(sb)
    sb.run("send", "-s", "snap", "-b", b, "seq 1 500\r")
    # The output line, not the 500 in the typed command.
    assert _wait(
        lambda: "500" in sb.run("capture", "-s", "snap", "-b", b).stdout.split("\n")
    )
    rows = json.loads(sb.run("block", "call", "-s", "snap", "-b", b, "size").stdout)
    screen = block_screen(sb.rex, "snap", b)
    assert len(screen) == rows["rows"]
    assert "500" in screen and "1" not in screen  # line 1 scrolled away


@e2e
def test_replayed_scrollback_alone_is_not_a_prompt(sandbox):
    from tmux2rex.build import wait_ready

    sb = sandbox
    res = json.loads(
        sb.run(
            "new", "slow", "--shell=none", "--json", "--",
            "/bin/sh", "-c", "printf 'old one\\nold two\\n'; sleep 30",
        ).stdout
    )
    b = res["initial_windows"][0]["block_ids"][0]
    assert _wait(lambda: "old two" in (sb.rex.capture("slow", b) or ""))
    # A shell still starting up shows only the replay: not ready.
    assert not wait_ready(sb.rex, "slow", b, None, timeout=3, replayed=2)
    assert not wait_ready(sb.rex, "slow", b, "old two", timeout=2, replayed=2)
    assert not wait_ready(sb.rex, "slow", b, "$", timeout=2, replayed=2)
    # Without a replay, a steady screen is the prompt.
    assert wait_ready(sb.rex, "slow", b, None, timeout=5, replayed=0)
