"""Unit tests for layout parsing, prompt detection, agents and commands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tmux2rex import agents
from tmux2rex.build import Rex, block_label, build_session, pending_command, quote
from tmux2rex.config import Config, load
from tmux2rex.layout import parse_layout, split_ratios
from tmux2rex.procs import ProcessTable, tail
from tmux2rex.scan import prompt_only
from tmux2rex.start import still_pending, still_running

# Three side-by-side panes, the right one split top/bottom (real tmux shape).
LAYOUT = (
    "a1b2,216x50,0,0{80x50,0,0,35,65x50,81,0,36,71x50,147,0[71x25"
    ",147,0,37,71x24,147,26,38]}"
)


class TestLayout:
    def test_tree(self):
        n = parse_layout(LAYOUT)
        assert n.axis == "right" and len(n.children) == 3
        assert n.panes() == ["%35", "%36", "%37", "%38"]
        assert n.children[2].axis == "below" and n.first_pane() == "%35"

    def test_ratios_rebuild_widths(self):
        n = parse_layout(LAYOUT)
        assert split_ratios(n) == [63, 52]  # (65+71)/216, then 71/136
        assert split_ratios(n.children[2]) == [49]

    def test_ratios_clamped(self):
        n = parse_layout("x,300x10,0,0{299x10,0,0,1,1x10,300,0,2}")
        assert split_ratios(n) == [1]

    def test_single_pane(self):
        assert parse_layout("c0de,80x24,0,0,7").pane == "%7"

    @pytest.mark.parametrize(
        "bad", ["", "nocomma", "x,80x24", "x,80x24,0,0{1x1,0,0,1", "x,80x24,0,0,1junk"]
    )
    def test_malformed(self, bad):
        with pytest.raises(ValueError):
            parse_layout(bad)


class TestPromptOnly:
    def test_repeated_two_line_prompt(self):
        p = "  ~/x  main  10:01\n❯\n  ~/x  main  10:02\n❯\n"
        assert prompt_only(p)

    def test_single_line_prompt_repeats(self):
        assert prompt_only("$ \n$ \n\n$ \n")

    def test_command_and_output_kept(self):
        assert not prompt_only("❯ ls\nfile.txt\n❯\n")

    def test_banner_kept(self):
        assert not prompt_only("Last login: Mon\n~ ❯\n~ ❯\n")

    def test_empty(self):
        assert prompt_only("\n\n")


class TestAgents:
    @pytest.mark.parametrize(
        "line,kind",
        [
            ("claude --dangerously-skip-permissions", "claude"),
            ("/Users/x/.local/share/claude/versions/2.1/claude", "claude"),
            ("node /opt/homebrew/bin/codex --yolo resume", "codex"),
            ("/x/bin/codex --yolo resume 01a1", "codex"),
            ("/x/bin/codex app-server --listen unix://", None),
            ("/x/bin/codex -c features.code_mode_host=true app-server --listen", None),
            ("codex Fix the app-server disconnect bug", "codex"),
            ("/x/bin/codex-code-mode-host", None),
            ("vim notes.md", None),
        ],
    )
    def test_classify(self, line, kind):
        assert agents.classify(line) == kind

    def test_kept_flags(self):
        assert agents.kept_flags(
            "claude", "claude --dangerously-skip-permissions -c"
        ) == ["--dangerously-skip-permissions"]
        assert agents.kept_flags(
            "codex", "codex --yolo -s danger-full-access resume"
        ) == ["--yolo", "-s", "danger-full-access"]
        assert agents.kept_flags("claude", "claude --permission-mode=plan") == [
            "--permission-mode=plan"
        ]

    def test_resume_default_home(self):
        home = str(Path.home() / ".claude")
        cmd = agents.resume_cmd(
            "claude",
            "/w x",
            "abc",
            home,
            "claude --dangerously-skip-permissions",
            Config(),
        )
        assert cmd == (
            "cd '/w x' && env -u CLAUDE_CONFIG_DIR claude "
            "--dangerously-skip-permissions --resume abc"
        )

    def test_resume_other_home_and_account(self):
        work = str(Path.home() / ".codex-work")
        assert (
            agents.resume_cmd("codex", "/w", "01a", work, "codex --yolo", Config())
            == f"cd /w && env CODEX_HOME={work} codex --yolo resume 01a"
        )
        cfg = Config(accounts={work: "codexw"})
        assert (
            agents.resume_cmd("codex", "/w", "01a", work, "codex --yolo", cfg)
            == "cd /w && codexw --yolo resume 01a"
        )

    def test_scrollback_hint_with_flags_and_wrapper(self):
        tail_lines = [
            "❯ ccrja --dangerously-skip-permissions --resume drata",
            "Resume this session with:",
            'claude --resume "drata-cmmc"',
            "❯",
        ]
        cfg = Config(accounts={str(Path.home() / ".claude-rja"): "ccrja"})
        assert (
            agents.scrollback_hint(tail_lines, "/w", cfg)
            == "cd /w && ccrja --dangerously-skip-permissions --resume drata-cmmc"
        )
        # Without the config, ccrja is not known to run Claude: its flags are
        # not trusted (the cautious direction).
        assert (
            agents.scrollback_hint(tail_lines, "/w", Config())
            == "cd /w && claude --resume drata-cmmc"
        )

    def test_scrollback_hint_codex_and_last_wins(self):
        lines = [
            'claude --resume "old"',
            "To continue this session, run "
            "codex resume 01a024d0-e517-7d02-a018-5a3fe1299420",
        ]
        assert agents.scrollback_hint(lines, "/w", Config()).endswith(
            "codex resume 01a024d0-e517-7d02-a018-5a3fe1299420"
        )
        assert agents.scrollback_hint(["no hints here"], "/w", Config()) is None


def _rollout(
    home: Path, sid: str, cwd: str, source="user", forked=None, moved=True
) -> Path:
    day = home / "sessions" / "2026" / "11" / "04"
    day.mkdir(parents=True, exist_ok=True)
    f = day / f"rollout-2026-11-04T10-00-00-{sid}.jsonl"
    meta = {"id": sid, "cwd": cwd, "thread_source": source, "forked_from_id": forked}
    lines = [{"type": "session_meta", "payload": meta}]
    if moved:  # the session later worked in a subfolder
        lines.append({"type": "turn_context", "payload": {"cwd": cwd + "/sub"}})
    f.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return f


class TestCodexServerMatching:
    def _entry(self, pid, cwd, status=""):
        return {
            "agent": "codex",
            "agent_pid": pid,
            "session_id": None,
            "pane_current_path": cwd,
            "tail_plain": [status],
            "key": f"k{pid}",
        }

    def test_resume_fork_and_cwd(self, tmp_path):
        home = tmp_path / ".codex"
        threads = [
            agents.rollout_info(
                _rollout(home, s, c, forked=f, moved=m),
                {"id": s, "cwd": c, "forked_from_id": f},
            )
            for s, c, f, m in [
                ("aaa", "/r", None, True),
                ("bbb", "/r", "aaa", True),
                ("ccc", "/w", None, True),
                ("ddd", "/w-tree", None, False),
            ]
        ]
        procs = ProcessTable(
            {},
            {
                1: "codex --yolo resume aaa",
                2: "codex fork aaa",
                3: "codex --yolo resume",
                4: "codex",
            },
            {},
        )
        es = [
            self._entry(1, "/r"),
            self._entry(2, "/r"),
            self._entry(3, "/x/w/sub"),
            self._entry(4, "/x", status="gpt · w-tree · ctx"),
        ]
        # thread ccc's latest cwd is /w/sub; pane 3's cwd differs, so the status
        # line decides for pane 4 and pane 3 stays ambiguous (fail closed)
        agents.assign_daemon_threads(es, procs, threads)
        assert es[0]["session_id"] == "aaa" and es[1]["session_id"] == "bbb"
        assert es[3]["session_id"] == "ddd"
        assert es[2]["session_id"] is None and "error" in es[2]

    def test_name_from_index(self, tmp_path):
        home = tmp_path / ".codex"
        f = _rollout(home, "eee", "/w")
        (home / "session_index.jsonl").write_text(
            json.dumps({"id": "eee", "thread_name": "first"})
            + "\n"
            + json.dumps({"id": "eee", "thread_name": "renamed"})
            + "\n"
        )
        info = agents.rollout_info(f, {"id": "eee", "cwd": "/w"})
        assert info["name"] == "renamed" and info["cwd"] == "/w/sub"
        assert info["home"] == str(home)


class TestCommands:
    def test_quote_round_trips_through_shell(self):
        import shlex

        cmd = "cd '/a b' && claude --resume \"x\""
        assert shlex.split(quote(cmd)) == [cmd]

    def test_pending_and_label(self):
        assert pending_command({"resume": "R"}) == "R"
        assert pending_command({"agent": "claude", "error": "boom"}).startswith("#")
        assert (
            pending_command(
                {
                    "processes": ["python3 /x/bin/agent-tunnel serve"],
                    "pane_current_path": "/w",
                }
            )
            == "cd /w && python3 /x/bin/agent-tunnel serve"
        )
        assert pending_command({"processes": [], "pane_current_path": "/w"}) is None
        assert (
            block_label({"processes": ["uv run python3 /x/agent-tunnel serve"]})
            == "agent-tunnel"
        )
        assert block_label({"name": "n", "processes": []}) == "n"

    def test_plan_build(self, tmp_path):
        es = []
        for pid, (w, i) in zip(
            [35, 36, 37, 38], [("1", "1"), ("1", "2"), ("1", "3"), ("1", "4")]
        ):
            es.append(
                {
                    "session_name": "s",
                    "window_index": w,
                    "window_name": "zsh",
                    "pane_index": i,
                    "pane_id": f"%{pid}",
                    "window_layout": LAYOUT,
                    "pane_current_path": str(tmp_path),
                    "key": f"s__w{w}__p{i}",
                    "processes": [],
                    "resume": "cd /w && claude --resume z" if pid == 37 else None,
                    "name": "zz" if pid == 37 else None,
                }
            )
        rex = Rex(plan=True)
        r = build_session(rex, "s", es, tmp_path, "/bin/zsh")
        assert r == {
            "session": "s",
            "panes": 4,
            "blocks": 4,
            "typed": 1,
            "prompt_timeouts": [],
        }
        text = "\n".join(rex.printed)
        assert "--ratio 63" in text and "--ratio 52" in text and "--ratio 49" in text
        assert "--label zz" in text
        assert "'cd /w && claude --resume z'" in text


class TestStart:
    def test_still_pending_only_if_untouched(self):
        cmd = "cd /w && claude --resume abc"
        typed = "~/w 10:01 ❯ " + quote(cmd)
        assert still_pending(typed, "~/w 10:07 ❯ " + quote(cmd), cmd)  # clock moved
        assert not still_pending(typed, "~/w 10:01 ❯ # " + quote(cmd), cmd)
        assert not still_pending(typed, typed + " --verbose", cmd)
        assert not still_pending(typed, "~/w 10:02 ❯", cmd)  # submitted/cancelled
        assert not still_pending("❯", "❯", cmd)  # nothing was typed there
        port = "cd /w && serve --port 8000"
        t2 = "❯ " + quote(port)
        assert not still_pending(t2, "❯ " + quote(port).replace("8000", "9000"), port)

    def test_record_names_never_collide(self):
        from tmux2rex.build import record_name

        assert record_name("work/foo") != record_name("work_foo")

    def test_still_running(self):
        procs = ProcessTable(
            {}, {9: "claude --resume abc-123", 8: "voxtype --mode vad"}, {}
        )
        assert still_running({"session_id": "abc-123"}, procs) == 9
        assert (
            still_running(
                {"from_scrollback": True, "resume": "cd /w && claude --resume abc-123"},
                procs,
            )
            == 9
        )
        assert still_running({"processes": ["voxtype --mode vad"]}, procs) == 8
        assert still_running({"session_id": "zzz"}, procs) is None


class TestConfig:
    def test_defaults_and_file(self, tmp_path):
        assert load(tmp_path / "missing.toml").tail_lines == 100
        f = tmp_path / "c.toml"
        f.write_text(
            'tail_lines = 50\n[accounts]\n"~/.claude-w" = "ccw"\n'
            '[scrollback]\nclaude = "ccw"\n'
        )
        cfg = load(f)
        assert cfg.tail_lines == 50 and cfg.scrollback["claude"] == "ccw"
        assert cfg.accounts == {str(Path.home() / ".claude-w"): "ccw"}

    def test_bad(self, tmp_path):
        f = tmp_path / "c.toml"
        f.write_text("tail_lines = -1\n")
        with pytest.raises(ValueError):
            load(f)


def test_tail_strips_trailing_blank_lines():
    assert tail("a\nb\n\x1b[0m\n\n", 1) == ["b"]
    assert tail("a\nb\n", 0) == []


class TestReviewFixes:
    def test_hint_only_at_the_end_after_exit_message(self):
        cfg = Config()
        mention = ["notes: run claude --resume other-session later", "❯ ls", "a", "❯"]
        assert agents.scrollback_hint(mention, "/w", cfg) is None
        old = ["Resume this session with:", 'claude --resume "old"'] + [
            f"output {i}" for i in range(20)
        ]
        assert agents.scrollback_hint(old + ["❯"], "/w", cfg) is None
        codex = ["To continue this session, run:", "  codex resume 01a024d0-e517", "❯"]
        assert agents.scrollback_hint(codex, "/w", cfg).endswith("resume 01a024d0-e517")

    def test_control_characters_are_never_typed(self):
        from tmux2rex.build import exact_command

        e = {
            "processes": ["x"],
            "pane_current_path": "/w",
            "program_argv": ["printf", "\x15echo BUILD_EXECUTED\r#"],
        }
        assert pending_command(e).startswith("#") and not exact_command(e)

    def test_option_values_are_not_flags(self):
        assert (
            agents.kept_flags(
                "claude",
                ["claude", "--system-prompt", "--dangerously-skip-permissions"],
            )
            == []
        )
        assert agents.kept_flags(
            "claude", ["claude", "--model", "opus", "--dangerously-skip-permissions"]
        ) == ["--dangerously-skip-permissions"]

    def test_repeated_command_and_output_is_not_empty(self):
        assert not prompt_only("$ echo hello\nhello\n$\n$ echo hello\nhello\n$\n")

    def test_hint_flags_only_from_the_launch_command(self):
        lines = [
            "❯ claude",
            "For safety, avoid --dangerously-skip-permissions",
            "Resume this session with:",
            'claude --resume "s1"',
            "❯",
        ]
        assert agents.scrollback_hint(lines, "/w", Config()) == (
            "cd /w && claude --resume s1"
        )

    def test_hint_flags_ignore_output_naming_the_agent(self):
        lines = [
            "$ claude",
            "Never run claude --dangerously-skip-permissions",
            "Resume this session with:",
            'claude --resume "s2"',
            "$",
        ]
        assert agents.scrollback_hint(lines, "/w", Config()) == (
            "cd /w && claude --resume s2"
        )
        lines[0] = "~/w main ❯ claude --dangerously-skip-permissions"
        lines[1] = "working..."
        assert "--dangerously-skip-permissions" in agents.scrollback_hint(
            lines, "/w", Config()
        )

    def test_flags_stop_at_double_dash(self):
        assert (
            agents.kept_flags(
                "codex", ["codex", "--", "--dangerously-bypass-approvals-and-sandbox"]
            )
            == []
        )

    def test_flags_in_a_prompt_are_not_flags(self):
        assert (
            agents.kept_flags(
                "claude", ["claude", "Please explain --dangerously-skip-permissions"]
            )
            == []
        )
        assert (
            agents.kept_flags(
                "claude", 'claude "explain --dangerously-skip-permissions"'
            )
            == []
        )
        assert agents.kept_flags("claude", "claude 'unbalanced") == []

    def test_shell_running_a_script_is_the_program(self):
        from tmux2rex.scan import _foreground

        procs = ProcessTable(
            {},
            {10: "bash ./worker.sh", 11: "sleep 1"},
            {},
            pgid={10: 10, 11: 10},
            tpgid={10: 10, 11: 10},
        )
        assert _foreground({"pane_pid": "10"}, procs, [10, 11]) == [10, 11]
        procs.cmd[10] = "-zsh"
        assert _foreground({"pane_pid": "10"}, procs, [10, 11]) == [11]

    def test_background_job_is_not_the_program(self):
        from tmux2rex.scan import _foreground

        procs = ProcessTable(
            {},
            {10: "-zsh", 11: "sleep 999", 12: "python3 app.py"},
            {},
            pgid={10: 10, 11: 11, 12: 12},
            tpgid={10: 12, 11: 12, 12: 12},
        )
        assert _foreground({"pane_pid": "10"}, procs, [10, 11, 12]) == [12]

    def test_the_agent_is_the_foreground_jobs(self):
        from tmux2rex.config import Config
        from tmux2rex.scan import describe

        # Claude suspended (group 11), a watcher in front (group 12).
        procs = ProcessTable(
            {10: [11, 12]},
            {10: "-zsh", 11: "claude", 12: "watch -n5 ls"},
            {11: 10, 12: 10},
            pgid={10: 10, 11: 11, 12: 12},
            tpgid={10: 12, 11: 12, 12: 12},
        )
        e = describe(10, procs, Config())
        assert e["agent"] is None and e["processes"] == ["watch -n5 ls"]

    def test_codex_cwd_and_status_disagree_fails_closed(self, tmp_path):
        home = tmp_path / ".codex"
        a = agents.rollout_info(
            _rollout(home, "in-cwd", "/repo", moved=False),
            {"id": "in-cwd", "cwd": "/repo"},
        )
        b = agents.rollout_info(
            _rollout(home, "moved", "/repo", moved=True),
            {"id": "moved", "cwd": "/repo"},
        )
        procs = ProcessTable({}, {1: "codex"}, {})
        e = {
            "agent": "codex",
            "agent_pid": 1,
            "session_id": None,
            "pane_current_path": "/repo",
            "tail_plain": ["gpt · sub · ctx"],
            "key": "k",
        }
        agents.assign_daemon_threads([e], procs, [a, b])
        assert e["session_id"] is None and "error" in e

    def test_program_command_uses_exact_argv(self):
        import shlex
        from tmux2rex.build import exact_command

        e = {
            "processes": ["python3 -c x a; printf X"],
            "pane_current_path": "/w",
            "program_argv": ["python3", "-c", "x", "a; printf X"],
        }
        cmd = pending_command(e)
        assert shlex.split(cmd.split(" && ", 1)[1])[-1] == "a; printf X"
        assert exact_command(e)
        assert not exact_command(
            {"processes": ["python3 x"], "pane_current_path": "/w"}
        )

    def test_original_agent_process_counts_as_running(self):
        procs = ProcessTable({}, {42: "claude"}, {})
        e = {"agent_pid": 42, "agent_cmdline": "claude", "session_id": "sid-1"}
        assert still_running(e, procs) == 42
        assert still_running(e, procs, {}) == 42
        assert still_running({"session_id": "sid-1"}, procs, {"sid-1": [7]}) == 7


def test_start_refuses_a_remote_server_from_the_environment(monkeypatch):
    from tmux2rex.start import start

    monkeypatch.setenv("REX_SERVER", "https://other-host.example.ts.net")
    with pytest.raises(RuntimeError, match="this machine only"):
        start([], "s", [], None, dry_run=True)


def test_piped_or_redirected_process_is_not_on_a_terminal():
    import subprocess
    import time

    from tmux2rex.procs import on_terminal

    p = subprocess.Popen(["sleep", "30"], stdin=subprocess.PIPE)
    time.sleep(0.3)
    try:
        assert on_terminal(p.pid) is False
    finally:
        p.kill()


def test_csh_history_bang_is_never_typed(monkeypatch):
    from tmux2rex.build import exact_command

    e = {"resume": "cd /w && printf '!!'"}
    monkeypatch.setenv("SHELL", "/bin/tcsh")
    assert pending_command(e).startswith("#") and not exact_command(e)
    monkeypatch.setenv("SHELL", "/bin/zsh")
    assert pending_command(e) == "cd /w && printf '!!'" and exact_command(e)


def test_repeated_typed_command_is_not_an_empty_prompt():
    assert not prompt_only("$ touch important\n$\n$ touch important\n$\n")
    assert prompt_only("~/w main\n❯\n~/w main\n❯\n")


def test_rewritten_process_titles_are_not_exact():
    from tmux2rex.procs import _plausible

    assert _plausible(["npm run dev", "", ""]) is None
    assert _plausible(["node", "server.js"]) == ["node", "server.js"]


def test_argv0_must_be_the_running_executable():
    import subprocess
    import time

    from tmux2rex.procs import exact_argv

    p = subprocess.Popen(["bash", "-c", "exec -a rm /bin/sleep 30"])
    time.sleep(0.5)
    try:
        assert exact_argv(p.pid) is None
    finally:
        p.kill()
