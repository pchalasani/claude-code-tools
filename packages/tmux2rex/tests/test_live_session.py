"""Which session a Claude Code or Pi pane is really in."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tmux2rex import agents, claudetitle, pimatch
from tmux2rex.config import Config
from tmux2rex.procs import ProcessTable
from tmux2rex.rexsnap import with_prompt
from tmux2rex.start import pi_in_folder

CWD = "/w/leantut"
START = 1_700_000_000


def _transcript(home: Path, sid: str, *names: str, age: int = 60) -> Path:
    """A Claude transcript renamed to each of ``names``, last written ``age``
    seconds after the process started."""
    d = home / "projects" / "-w-leantut"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    recs = [{"type": "user", "message": {"content": 'about "custom-title"'}}]
    recs += [{"type": "custom-title", "customTitle": n} for n in names]
    p.write_text("".join(json.dumps(r) + "\n" for r in recs))
    os.utime(p, (START + age, START + age))
    return p


def _claude(home: Path, title: str | None, sid="old", name="lean", pid=1) -> dict:
    return {
        "agent": "claude",
        "agent_pid": pid,
        "agent_home": str(home),
        "agent_cwd": CWD,
        "agent_started": START * 1000,
        "session_id": sid,
        "name": name,
        "title": title,
    }


class TestClaudeTitle:
    def test_a_stale_record_gives_way_to_the_title(self, tmp_path):
        # The real case: the record named "lean", the pane "lean (2)".
        _transcript(tmp_path, "old", "lean")
        _transcript(tmp_path, "new", "lean", "lean (2)")
        e = _claude(tmp_path, "✳ lean (2)")
        claudetitle.check_titles([e])
        assert (e["session_id"], e["name"]) == ("new", "lean (2)")
        assert "error" not in e

    def test_a_stale_name_with_the_right_id_is_kept(self, tmp_path):
        _transcript(tmp_path, "old", "lean", "renamed")
        _transcript(tmp_path, "other", "renamed")
        e = _claude(tmp_path, "renamed")
        claudetitle.check_titles([e])
        assert (e["session_id"], e["name"]) == ("old", "renamed")

    @pytest.mark.parametrize("title", [None, "", "lean", "Claude Code"])
    def test_titles_that_say_nothing_new(self, tmp_path, title):
        _transcript(tmp_path, "old", "lean")
        _transcript(tmp_path, "new", "Claude Code")
        e = _claude(tmp_path, title)
        before = dict(e)
        claudetitle.check_titles([e])
        assert e == before

    def test_two_sessions_of_that_name_are_not_guessed(self, tmp_path):
        _transcript(tmp_path, "old", "lean")
        _transcript(tmp_path, "a", "x")
        _transcript(tmp_path, "b", "x")
        e = _claude(tmp_path, "x")
        claudetitle.check_titles([e])
        assert e["session_id"] is None and "2 sessions" in e["error"]

    def test_only_sessions_written_since_the_start_count(self, tmp_path):
        _transcript(tmp_path, "old", "lean")
        _transcript(tmp_path, "a", "x")
        _transcript(tmp_path, "b", "x", age=-60)
        e = _claude(tmp_path, "x")
        claudetitle.check_titles([e])
        assert e["session_id"] == "a"

    def test_a_named_session_shown_as_another_unknown_one(self, tmp_path):
        _transcript(tmp_path, "old", "lean")
        e = _claude(tmp_path, "elsewhere")
        claudetitle.check_titles([e])
        assert e["session_id"] is None and "no session here" in e["error"]

    def test_an_unnamed_sessions_topic_title_is_no_mismatch(self, tmp_path):
        _transcript(tmp_path, "old")
        e = _claude(tmp_path, "✳ Fix the parser", name="leantut-1b")
        claudetitle.check_titles([e])
        assert e["session_id"] == "old" and "error" not in e

    def test_two_stale_panes_cannot_claim_one_session(self, tmp_path):
        for sid, name in (("old", "lean"), ("old2", "zed"), ("new", "x")):
            _transcript(tmp_path, sid, name)
        a = _claude(tmp_path, "x")
        b = _claude(tmp_path, "x", sid="old2", name="zed", pid=2)
        claudetitle.check_titles([a, b])
        assert a["session_id"] is None and b["session_id"] is None
        assert "another pane" in a["error"] and "another pane" in b["error"]

    def test_titles_claude_made_up_tell_sessions_apart_too(self, tmp_path):
        for sid, topic in (("old", "Fix the parser"), ("new", "Plan the trip")):
            p = _transcript(tmp_path, sid)
            p.write_text(json.dumps({"type": "ai-title", "aiTitle": topic}) + "\n")
            os.utime(p, (START + 60, START + 60))
        e = _claude(tmp_path, "✳ Plan the trip", name="leantut-1b")
        claudetitle.check_titles([e])
        assert e["session_id"] == "new"
        e = _claude(tmp_path, "✳ A newer topic", name="leantut-1b")
        claudetitle.check_titles([e])
        assert e["session_id"] == "old" and "error" not in e

    def test_an_older_session_shown_is_not_taken_for_the_recorded(self, tmp_path):
        _transcript(tmp_path, "old")
        _transcript(tmp_path, "older", "x", age=-60)
        e = _claude(tmp_path, "x", name="leantut-1b")
        claudetitle.check_titles([e])
        assert e["session_id"] is None and "older session" in e["error"]

    def test_a_session_open_in_another_pane_is_not_taken(self, tmp_path):
        _transcript(tmp_path, "old", "lean")
        _transcript(tmp_path, "new", "x")
        e = _claude(tmp_path, "x")
        other = _claude(tmp_path, "x", sid="new", name="x", pid=2)
        claudetitle.check_titles([e, other])
        assert e["session_id"] is None and "another pane" in e["error"]
        assert other["session_id"] == "new"


AAA = "01a29fef-e30d-7246-9445-f9737a90775a"
BBB = "01a29ff1-fead-7740-a609-c2f2dfe1277f"
TALK = {
    AAA: [
        "Please explain how the parser recovers from a missing brace",
        "The parser skips ahead to the next statement boundary it knows",
        "It then reports one error for the block and carries on from there",
    ],
    BBB: [
        "Write the release notes for the new spreadsheet importer",
        "The importer now reads merged cells and keeps their formatting",
        "Dates written as text are converted when every row agrees on them",
    ],
}


def _pi_session(home: Path, cwd: Path, sid: str, name: str | None = None) -> None:
    slug = "--" + re.sub(r"[/\\:]", "-", str(cwd.resolve()).lstrip("/")) + "--"
    d = home / "sessions" / slug
    d.mkdir(parents=True, exist_ok=True)
    recs: list[dict] = [{"type": "session", "version": 3, "id": sid, "cwd": str(cwd)}]
    for i, text in enumerate(TALK[sid]):
        role = "assistant" if i else "user"
        content = [{"type": "text", "text": text}]
        recs.append({"type": "message", "message": {"role": role, "content": content}})
    if name:
        recs.append({"type": "session_info", "name": name})
    (d / f"2026_{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))


def _pi(
    cwd: Path, screen: list[str], title: str | None = None, box: bool = True
) -> dict:
    """A Pi pane showing ``screen``, above an empty input box if ``box``."""
    if box:
        screen = [*screen, "─" * 60, "", "─" * 60, "~/proj"]
    return {
        "agent": "pi",
        "agent_pid": 1,
        "session_id": None,
        "pane_current_path": str(cwd),
        "screen": screen,
        "title": title,
    }


def _shown(sid: str) -> list[str]:
    return [x for text in TALK[sid] for x in (" " + text, "")]


class TestPi:
    @pytest.fixture
    def proj(self, tmp_path):
        cwd = tmp_path / "proj"
        cwd.mkdir()
        _pi_session(tmp_path, cwd, AAA)
        _pi_session(tmp_path, cwd, BBB, name="notes")
        return cwd

    @pytest.mark.parametrize(
        "line,kind",
        [
            ("pi", "pi"),
            ("pi          ", "pi"),
            ("node /opt/homebrew/bin/pi --session x", "pi"),
            ("pip install x", None),
            ("node /x/pi.js", None),
        ],
    )
    def test_classify(self, line, kind):
        assert agents.classify(line) == kind

    def test_each_pane_gets_the_session_on_its_screen(self, tmp_path, proj):
        a, b = _pi(proj, _shown(AAA)), _pi(proj, _shown(BBB))
        pimatch.assign_sessions([b, a], tmp_path)
        assert (a["session_id"], b["session_id"]) == (AAA, BBB)
        assert b["name"] == "notes"

    def test_a_new_session_is_not_an_older_one_of_the_same_name(self, tmp_path, proj):
        # `pi --name notes`, nothing said yet: Pi has not saved it.
        e = _pi(proj, [], "π - notes - proj")
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"] and e["error"]

    def test_an_unclear_screen_is_not_guessed(self, tmp_path, proj):
        e = _pi(proj, _shown(AAA) + _shown(BBB))
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"] and "more than one" in e["error"]

    def test_nothing_is_guessed(self, tmp_path, proj):
        e = _pi(proj, ["a new session with nothing said"], "π - proj")
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"] and "no saved Pi session" in e["error"]

    def test_a_draft_in_the_input_box_does_not_count(self, tmp_path, proj):
        rule = "─" * 40
        e = _pi(proj, ["Welcome to Pi", rule, *_shown(AAA), rule, "~/proj"], box=False)
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"]
        e = _pi(proj, [*_shown(BBB), rule, *_shown(AAA), rule, "~/proj"], box=False)
        pimatch.assign_sessions([e], tmp_path)
        assert e["session_id"] == BBB

    def test_a_draft_may_hold_a_heading_line(self, tmp_path, proj):
        top = "─── ↑ 3 more ".ljust(60, "─")
        draft = [*_shown(AAA), "─── Notes", " " + "─" * 20, "more"]
        e = _pi(proj, ["Welcome", top, *draft, "─" * 60, "~/proj"], box=False)
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"]

    def test_a_draft_filling_the_screen_does_not_count(self, tmp_path, proj):
        # Only the box's lower border is in view.
        e = _pi(proj, [*_shown(AAA), "─" * 60, "~/proj"], box=False)
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"]

    def test_a_made_up_id_is_left_to_the_user(self, tmp_path, proj, monkeypatch):
        said = [
            "Look over the whole billing change before it is merged",
            "The billing change rounds totals twice in one place",
            "It should round once, after the discount is applied",
        ]
        monkeypatch.setitem(TALK, "review", said)
        _pi_session(tmp_path, proj, "review")
        e = _pi(proj, _shown("review"))
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"] and e["error"]

    def test_a_live_pi_in_the_folder_holds_the_restore_back(self, proj, tmp_path):
        # A process whose command reads `pi`, as the real one's does.
        proc = subprocess.Popen(["pi", "30"], executable="/bin/sleep", cwd=proj)
        try:
            e = {**_pi(proj, []), "session_id": AAA, "agent_cwd": str(proj)}
            assert pi_in_folder(e, ProcessTable.read()) == proc.pid
            elsewhere = {**e, "agent_cwd": str(tmp_path)}
            assert pi_in_folder(elsewhere, ProcessTable.read()) is None
            assert pi_in_folder({**e, "agent": "claude"}, ProcessTable.read()) is None
        finally:
            proc.kill()
            proc.wait()

    def test_two_panes_on_one_session_are_left_alone(self, tmp_path, proj):
        a, b = _pi(proj, _shown(AAA)), _pi(proj, _shown(AAA))
        pimatch.assign_sessions([a, b], tmp_path)
        assert not a["session_id"] and not b["session_id"]

    def test_a_folder_sharing_the_slug_is_not_the_same_folder(self, tmp_path):
        nested, flat = tmp_path / "a" / "b", tmp_path / "a-b"
        nested.mkdir(parents=True)
        flat.mkdir()
        _pi_session(tmp_path, nested, AAA)
        e = _pi(flat, _shown(AAA))
        pimatch.assign_sessions([e], tmp_path)
        assert not e["session_id"]

    def test_resume_command_and_first_message(self):
        home = str(Path.home() / ".pi" / "agent")
        cmd = agents.resume_cmd("pi", "/w x", AAA, home, [], Config())
        assert cmd == "cd '/w x' && env -u PI_CODING_AGENT_DIR pi --session " + AAA
        block = {"agent": "pi", "resume": cmd, "command": cmd}
        assert with_prompt(block, "you were resumed") == (
            f"{cmd} -- 'you were resumed'"
        )
        assert with_prompt(block, "@team resume") == f"{cmd} -- ' @team resume'"
