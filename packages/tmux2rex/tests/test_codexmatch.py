"""Placing Codex panes that share a background server and a folder."""

from __future__ import annotations

import json
from pathlib import Path

from tmux2rex import agents, codexmatch
from tmux2rex.procs import ProcessTable


def _thread(home: Path, sid: str, cwd: str, name: str, said: list[str]) -> dict:
    """A rollout on disk with these messages, as ``rollout_info`` reads it."""
    day = home / "sessions" / "2026" / "12" / "21"
    day.mkdir(parents=True, exist_ok=True)
    f = day / f"rollout-2026-12-21T10-00-00-{sid}.jsonl"
    lines = [{"type": "session_meta", "payload": {"id": sid, "cwd": cwd}}]
    for i, text in enumerate(said):
        user = i % 2 == 0
        role, kind = ("user", "input_text") if user else ("assistant", "output_text")
        lines.append(
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": role,
                    "content": [{"type": kind, "text": text}],
                },
            }
        )
    f.write_text("".join(json.dumps(x) + "\n" for x in lines))
    with (home / "session_index.jsonl").open("a") as fh:
        fh.write(json.dumps({"id": sid, "thread_name": name}) + "\n")
    return agents.rollout_info(f, {"id": sid, "cwd": cwd})


def _pane(pid: int, title: str = "", screen: list[str] | None = None) -> dict:
    return {
        "agent": "codex",
        "agent_pid": pid,
        "session_id": None,
        "pane_current_path": "/repo",
        "tail_plain": screen or [],
        "title": title,
        "key": f"k{pid}",
    }


AUTOCON = [
    "Watch the autocon inbox and tell me when the reviewers reply.",
    (
        "**The Autocon GitHub inbox** is polling every five minutes; nothing new "
        "from the reviewers yet, and the `#865` feedback watch is still pending."
    ),
]
ELASTIC = [
    "Check the elastic production cluster health after the upgrade.",
    (
        "The elastic-gcp-prod cluster is green again: all 14 shards were "
        "reallocated and the snapshot repository verified cleanly."
    ),
]


class TestTitle:
    def test_name_before_the_folder(self):
        name = codexmatch.title_name("autocon-repo | farchat")
        assert name == ("autocon-repo", False)
        assert codexmatch.title_name("ato-platf... | farchat.elas...") == (
            "ato-platf",
            True,
        )
        assert codexmatch.title_name("~[farchat]") is None
        assert codexmatch.title_name(None) is None

    def test_truncated_name_matches_its_start(self, tmp_path):
        a = _thread(tmp_path, "a1", "/repo", "ato-platforms", [])
        b = _thread(tmp_path, "b1", "/repo", "autocon-repo", [])
        assert codexmatch.by_title("ato-platf... | x", [a, b]) == [a]
        assert codexmatch.by_title("ato-platf | x", [a, b]) == []


class TestText:
    def test_screen_lines_found_in_rollout_messages(self, tmp_path):
        a = _thread(tmp_path, "a1", "/repo", "autocon-repo", AUTOCON)
        b = _thread(tmp_path, "b1", "/repo", "elastic-gcp-prod", ELASTIC)
        # As the TUI draws it: bullets, wrapped lines, markup gone.
        screen = [
            "› Watch the autocon inbox and tell me when the reviewers reply.",
            "• The Autocon GitHub inbox is polling every five minutes; nothing",
            "  new from the reviewers yet, and the #865 feedback watch is still",
            "  pending.",
            "› Ask Codex to do anything",
        ]
        assert codexmatch.text_scores(screen, [a, b]) == {"a1": 3, "b1": 0}
        assert codexmatch.best_by_text(screen, [a, b]) == (a, 3)

    def test_unclear_screen_decides_nothing(self, tmp_path):
        a = _thread(tmp_path, "a1", "/repo", "x", AUTOCON)
        b = _thread(tmp_path, "b1", "/repo", "y", AUTOCON)  # the same words
        screen = AUTOCON[:1] + ["› Ask Codex to do anything"]
        assert codexmatch.best_by_text(screen, [a, b]) is None


class TestAssign:
    def test_title_then_screen_text_place_three_panes_in_one_folder(self, tmp_path):
        threads = [
            _thread(tmp_path, "a1", "/repo", "autocon-repo", AUTOCON),
            _thread(tmp_path, "b1", "/repo", "elastic-gcp-prod", ELASTIC),
            _thread(tmp_path, "c1", "/repo", "", ["Unrelated work on the docs site."]),
        ]
        cmds = {1: "codex --yolo", 2: "codex --yolo resume", 3: "codex"}
        procs = ProcessTable({}, cmds, {})
        panes = [
            _pane(1, "elastic-gcp-prod | farchat"),
            _pane(2, "~[farchat]", AUTOCON[1:]),  # no name: its screen decides
            _pane(3, "~[farchat]"),  # nothing to go on but what is left
        ]
        # AUTOCON[1] is one long line: wrap it as the TUI does.
        text = AUTOCON[1]
        wrapped = [text[i : i + 60] for i in range(0, len(text), 60)]
        panes[1]["tail_plain"] = ["› " + AUTOCON[0], *wrapped]
        agents.assign_daemon_threads(panes, procs, threads)
        assert panes[0]["session_id"] == "b1"
        assert panes[0]["match"] == "server: thread name in pane title"
        assert panes[1]["session_id"] == "a1"
        assert panes[1]["match"].startswith("server: screen")
        # Once the others are placed, the one thread left in its folder.
        assert panes[2]["session_id"] == "c1"
        assert panes[2]["match"] == "server: only open thread in pane cwd"

    def test_nothing_to_go_on_stays_unplaced(self, tmp_path):
        threads = [
            _thread(tmp_path, "a1", "/repo", "", AUTOCON),
            _thread(tmp_path, "b1", "/repo", "", ELASTIC),
        ]
        procs = ProcessTable({}, {1: "codex"}, {})
        pane = _pane(1, "~[farchat]")
        agents.assign_daemon_threads([pane], procs, threads)
        assert pane["session_id"] is None and "2 open threads" in pane["error"]

    def test_a_name_two_threads_share_falls_back(self, tmp_path):
        threads = [
            _thread(tmp_path, "a1", "/repo", "same", []),
            _thread(tmp_path, "b1", "/repo", "same", []),
        ]
        procs = ProcessTable({}, {1: "codex"}, {})
        pane = _pane(1, "same | farchat")
        agents.assign_daemon_threads([pane], procs, threads)
        assert pane["session_id"] is None and "error" in pane


class TestFailClosed:
    def test_a_title_whose_thread_is_taken_takes_no_other(self, tmp_path):
        threads = [
            _thread(tmp_path, "a1", "/repo", "migration api", []),
            _thread(tmp_path, "b1", "/repo", "migration db", []),
        ]
        procs = ProcessTable({}, {1: "codex", 2: "codex"}, {})
        panes = [_pane(1, "migration api | repo"), _pane(2, "migration api | repo")]
        agents.assign_daemon_threads(panes, procs, threads)
        assert panes[0]["session_id"] == "a1"
        assert panes[1]["session_id"] is None and "another pane" in panes[1]["error"]

    def test_a_stale_title_does_not_block_the_folder_guess(self, tmp_path):
        threads = [_thread(tmp_path, "b1", "/repo", "migration db", [])]
        procs = ProcessTable({}, {1: "codex"}, {})
        pane = _pane(1, "migration api | repo")  # left by an earlier program
        agents.assign_daemon_threads([pane], procs, threads)
        assert pane["session_id"] == "b1"

    def test_screen_text_never_settles_for_a_weaker_thread(self, tmp_path):
        strong = AUTOCON + [
            "Then rotate the reviewer tokens and post the summary to the channel.",
            "Rotated both reviewer tokens; the summary is posted in the channel.",
        ]
        threads = [
            _thread(tmp_path, "a1", "/repo", "", strong),
            _thread(tmp_path, "b1", "/repo", "", strong[:2] + ["Other work here."]),
        ]
        procs = ProcessTable({}, {1: "codex", 2: "codex"}, {})
        # Pane 1 already holds a1 (its resume id); pane 2's screen shows a1's
        # messages best, so it must not fall back to b1, which shares some.
        cmds = {1: "codex resume a1", 2: "codex"}
        procs = ProcessTable({}, cmds, {})
        first = _pane(1)
        second = _pane(2, "", ["› " + strong[0], strong[2], strong[3]])
        agents.assign_daemon_threads([first, second], procs, threads)
        assert first["session_id"] == "a1"
        assert second["session_id"] is None


class TestScreenFirst:
    def test_the_screen_wins_over_a_title(self, tmp_path):
        threads = [
            _thread(tmp_path, "a1", "/repo", "migration api", []),
            _thread(tmp_path, "b1", "/repo", "", ELASTIC),  # name not indexed yet
        ]
        procs = ProcessTable({}, {1: "codex"}, {})
        screen = ["› " + ELASTIC[0], *_wrap(ELASTIC[1])]
        pane = _pane(1, "migration... | repo", screen)
        agents.assign_daemon_threads([pane], procs, threads)
        assert pane["session_id"] == "b1"
        assert pane["match"].startswith("server: screen")

    def test_a_name_with_the_separator_in_it(self, tmp_path):
        a = _thread(tmp_path, "a1", "/repo", "api", [])
        b = _thread(tmp_path, "b1", "/repo", "api | db", [])
        assert codexmatch.by_title("api | db | repo", [a, b]) == [b]


def _wrap(text: str, width: int = 60) -> list[str]:
    return [text[i : i + width] for i in range(0, len(text), width)]


def test_a_full_title_outranks_a_cut_one(tmp_path):
    threads = [
        _thread(tmp_path, "a1", "/repo", "migration api", []),
        _thread(tmp_path, "b1", "/repo", "", []),
    ]
    procs = ProcessTable({}, {1: "codex", 2: "codex"}, {})
    cut, full = _pane(1, "migration... | repo"), _pane(2, "migration api | repo")
    agents.assign_daemon_threads([cut, full], procs, threads)
    assert full["session_id"] == "a1" and cut["session_id"] is None


def test_only_the_bottom_of_the_pane_counts(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "", AUTOCON)
    b = _thread(tmp_path, "b1", "/repo", "", ELASTIC)
    old = ["› " + AUTOCON[0], *_wrap(AUTOCON[1])] * 3  # what it showed before
    now = ["› " + ELASTIC[0], *_wrap(ELASTIC[1])]
    procs = ProcessTable({}, {1: "codex"}, {})
    # No screen capture: only the bottom of the text counts.
    pane = _pane(1, "", old + ["filler line"] * codexmatch.SCREEN_LINES + now)
    agents.assign_daemon_threads([pane], procs, [a, b])
    assert pane["session_id"] == "b1"


def test_two_cut_titles_the_screen_decides(tmp_path):
    threads = [
        _thread(tmp_path, "a1", "/repo", "migration api", AUTOCON),
        _thread(tmp_path, "b1", "/repo", "", []),
    ]
    procs = ProcessTable({}, {1: "codex", 2: "codex"}, {})
    blank = _pane(1, "migration... | repo")
    shows = _pane(2, "migration... | repo", ["› " + AUTOCON[0], *_wrap(AUTOCON[1])])
    agents.assign_daemon_threads([blank, shows], procs, threads)
    assert shows["session_id"] == "a1" and blank["session_id"] is None


def test_messages_before_a_lot_of_tool_output_still_count(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "", AUTOCON)
    with open(a["rollout"], "a") as fh:
        out = {"type": "response_item", "payload": {"type": "function_call_output",
                                                    "output": "x" * 1_000_000}}
        fh.writelines(json.dumps(out) + "\n" for _ in range(5))
    screen = ["› " + AUTOCON[0], *_wrap(AUTOCON[1])]
    assert codexmatch.text_scores(screen, [a]) == {"a1": 3}


def test_a_clear_screen_beats_a_cut_title_it_does_not_back(tmp_path):
    threads = [
        _thread(tmp_path, "a1", "/repo", "migration api", AUTOCON),
        _thread(tmp_path, "b1", "/repo", "", []),  # "migration db", not indexed
    ]
    procs = ProcessTable({}, {1: "codex", 2: "codex"}, {})
    cut = _pane(1, "migration... | repo")
    shows = _pane(2, "~[repo]", ["› " + AUTOCON[0], *_wrap(AUTOCON[1])])
    agents.assign_daemon_threads([cut, shows], procs, threads)
    assert shows["session_id"] == "a1" and cut["session_id"] is None


def test_markup_next_to_punctuation_reads_as_on_screen():
    assert codexmatch.norm("The deploy finished for **billing**.") == (
        "the deploy finished for billing."
    )
    line = "• Ran `make test` | all green"
    assert codexmatch.norm(line) == "ran make test all green"


def test_a_name_is_only_taken_from_its_own_index_record(tmp_path):
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "session_index.jsonl").write_text(
        json.dumps({"id": "a1", "thread_name": "real"}) + "\n"
        + json.dumps({"id": "b1", "thread_name": "Investigate a1"}) + "\n"
    )
    assert agents.codex_name(home, "a1") == "real"


def test_only_the_visible_screen_counts(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "", AUTOCON)
    b = _thread(tmp_path, "b1", "/repo", "", ELASTIC)
    old = ["› " + AUTOCON[0], *_wrap(AUTOCON[1])] * 2  # an earlier Codex
    now = ["› " + ELASTIC[0], *_wrap(ELASTIC[1])]
    procs = ProcessTable({}, {1: "codex"}, {})
    pane = _pane(1, "", old + now)
    pane["screen"] = now  # what the pane shows; the rest is scrollback
    agents.assign_daemon_threads([pane], procs, [a, b])
    assert pane["session_id"] == "b1"


def test_a_narrow_pane_is_read_across_its_wrapped_rows(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "", AUTOCON)
    b = _thread(tmp_path, "b1", "/repo", "", ELASTIC)
    import textwrap

    rows = ["› " + x for x in textwrap.wrap(AUTOCON[0], 30)]
    rows += [""] + ["• " + x for x in textwrap.wrap(AUTOCON[1].replace("**", ""), 30)]
    assert all(len(r) <= 32 for r in rows)
    assert codexmatch.best_by_text(rows, [a, b])[0] is a


def test_list_items_read_the_same_in_rollout_and_on_screen(tmp_path):
    items = ["check the worker logs", "restart the queue workers",
             "verify the dead letter queues", "notify the support channel"]
    said = ["Plan for tonight?", "\n".join("- " + x for x in items)]
    a = _thread(tmp_path, "a1", "/repo", "", said)
    screen = ["• " + x for x in items]
    assert codexmatch.text_scores(screen, [a]) == {"a1": 4}


def test_a_failed_screen_capture_is_no_evidence(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "a name", [])
    b = _thread(tmp_path, "b1", "/repo", "", AUTOCON)
    procs = ProcessTable({}, {1: "codex"}, {})
    pane = _pane(1, "a name | repo", ["› " + AUTOCON[0], *_wrap(AUTOCON[1])])
    pane["screen"] = []  # the capture failed: old text must not decide
    agents.assign_daemon_threads([pane], procs, [a, b])
    assert pane["session_id"] == "a1"


def test_a_screen_matching_two_threads_rules_out_the_title(tmp_path):
    a = _thread(tmp_path, "a1", "/repo", "", AUTOCON)
    b = _thread(tmp_path, "b1", "/repo", "", AUTOCON)  # the same work
    c = _thread(tmp_path, "c1", "/repo", "stale name", [])
    procs = ProcessTable({}, {1: "codex"}, {})
    pane = _pane(1, "stale name | repo", ["› " + AUTOCON[0], *_wrap(AUTOCON[1])])
    agents.assign_daemon_threads([pane], procs, [a, b, c])
    assert pane["session_id"] is None and "more than one" in pane["error"]
