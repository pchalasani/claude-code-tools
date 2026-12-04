"""rex2herdr: planning from a snapshot, and a real rebuild in a throwaway
herdr session (skipped when herdr is not installed)."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid

import pytest

from tmux2rex.rex2herdr import Herdr, migrate


def _snap(tmp_path) -> dict:
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    for d in (a, b, c):
        d.mkdir(exist_ok=True)
    tree = {
        "split": {
            "direction": "horizontal",
            "ratio": 0.7,
            "before": {"block_id": "block:A", "rect": [0, 0, 0.7, 1]},
            "after": {
                "split": {
                    "direction": "vertical",
                    "ratio": 0.25,
                    "before": {"block_id": "block:B", "rect": [0.7, 0, 0.3, 0.25]},
                    "after": {"block_id": "block:C", "rect": [0.7, 0.25, 0.3, 0.75]},
                }
            },
        }
    }
    win = {
        "window_id": "window:1",
        "label": "main",
        "layers": [{"kind": "tiled", "layout": tree, "blocks": []}],
    }
    blocks = [
        {"block_id": "block:A", "key": "proj/A", "label": "notes",
         "pane_current_path": str(a), "command": "cd /x && sleep 4242",
         "exact": True},
        {"block_id": "block:B", "key": "proj/B", "label": "shell",
         "pane_current_path": str(b), "command": None},
        {"block_id": "block:C", "key": "proj/C", "label": "shell",
         "pane_current_path": str(c),
         "command": "# codex was running here, but it cannot be resumed: x",
         "exact": False},
    ]
    return {"sessions": [{"session_id": "session:1", "label": "proj",
                          "windows": [win], "blocks": blocks}]}


def test_plan_mirrors_layout_and_queues_quoted(tmp_path):
    h = Herdr(plan=True, herdr="/nonexistent/herdr")
    res = migrate(h, _snap(tmp_path))
    cmds = "\n".join(h.printed)
    assert res["built"] == ["proj"]
    assert "workspace create" in cmds and "workspace rename planned:w1 proj" in cmds
    assert "tab rename" in cmds and "main" in cmds
    # Rex's ratio is the first part's share; herdr's --ratio is the same.
    assert "--direction right --ratio 0.7" in cmds
    assert "--direction down --ratio 0.25" in cmds
    # Built under a temporary name, renamed to the session's when complete.
    assert "'proj (rex2herdr: incomplete)'" in cmds and "workspace rename" in cmds
    assert "pane rename" in cmds and "notes" in cmds
    # Every line is typed inside quotes (never run), comments included.
    assert "send-text" in cmds and "'cd /x && sleep 4242'" in cmds
    assert "\"'# codex was running here" in cmds
    assert [q["exact"] for q in res["queued"]] == [True, False]
    assert "Enter" not in cmds and "pane run" not in cmds


HERDR = shutil.which("herdr")


@pytest.mark.skipif(not HERDR, reason="needs herdr")
def test_rebuild_in_throwaway_herdr_session(tmp_path):
    name = f"r2h-{uuid.uuid4().hex[:6]}"
    server = subprocess.Popen([HERDR, "--session", name, "server"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    h = Herdr(session=name)
    try:
        end = time.time() + 15
        while time.time() < end:
            if subprocess.run(h.argv("workspace", "list"),
                              capture_output=True).returncode == 0:
                break
            time.sleep(0.3)
        res = migrate(h, _snap(tmp_path))
        assert res["built"] == ["proj"] and len(res["queued"]) == 2, res
        ws = h.read("workspace", "list")["workspaces"]
        (w,) = [x for x in ws if x["label"] == "proj"]
        panes = h.read("pane", "list", "--workspace", w["workspace_id"])["panes"]
        assert len(panes) == 3
        lay = h.read("pane", "layout", "--pane", panes[0]["pane_id"])["layout"]
        got = sorted((s["direction"], round(s["ratio"], 2)) for s in lay["splits"])
        assert got == [("down", 0.25), ("right", 0.7)]
        first = [p for p in panes if p.get("label") == "notes"][0]["pane_id"]
        text = subprocess.run(h.argv("pane", "read", first, "--source", "visible"),
                              capture_output=True, text=True).stdout
        assert "'cd /x && sleep 4242'" in text
        # Nothing ran: the pane is still at its shell.
        info = h.read("pane", "process-info", "--pane", first)["process_info"]
        assert all(p["pid"] == info["shell_pid"] for p in info["foreground_processes"])
        # A second run finds the workspace and builds nothing.
        again = migrate(h, _snap(tmp_path))
        assert not again["built"] and again["skipped"][0]["session"] == "proj"
    finally:
        subprocess.run([HERDR, "session", "stop", name], capture_output=True)
        server.terminate()
        server.wait(10)
        subprocess.run([HERDR, "session", "delete", name], capture_output=True)


def test_no_queue_types_and_reports_nothing(tmp_path):
    h = Herdr(plan=True, herdr="/nonexistent/herdr")
    res = migrate(h, _snap(tmp_path), queue=False)
    assert not res["queued"] and "send-text" not in "\n".join(h.printed)


def test_control_characters_are_never_typed(tmp_path):
    snap = _snap(tmp_path)
    snap["sessions"][0]["blocks"][0]["command"] = "echo hi\rrm -rf x"
    h = Herdr(plan=True, herdr="/nonexistent/herdr")
    res = migrate(h, snap)
    assert "rm -rf" not in "\n".join(h.printed)
    assert any("control characters" in n for n in res["notes"])

