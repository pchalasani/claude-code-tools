"""End to end against the local Rex server, in a throwaway session.

The session runs a stand-in agent: a script that reports itself as Claude Code
with OSC 7501, prints some work, then echoes what it is typed. The session is
killed afterwards. Skipped when there is no Rex server here.
"""

import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from rexpane import rexio
from rexpane.cli import main
from rexpane.config import Host

REX = shutil.which("rex") or "rex"
pytestmark = pytest.mark.skipif(
    not shutil.which("rex") or not os.environ.get("REX_SERVER"),
    reason="no Rex server here")

AGENT = r"""
printf '\033]0;fp-test-pane\007'
printf '\033]7501;state=idle:app=claude-code\033\\'
echo "Refactoring the zebra-crossing parser in widgets.py"
echo "Tests for the zebra tokenizer now pass"
exec cat
"""


# The agent reports, then exits; a different program takes the pane (job
# control gives it the foreground, as in an interactive shell).
GONE = r"""
set -m
sh -c 'printf "\033]0;fp-test-pane\007\033]7501;state=done:app=claude-code\033\\"'
echo "Refactoring the zebra-crossing parser in widgets.py"
sleep 1
cat
"""


def start(tmp_path: Path, agent: str) -> Iterator[dict]:
    script = tmp_path / "agent.sh"
    script.write_text(agent)
    label = f"rexpane-test-{uuid.uuid4().hex[:6]}"
    out = subprocess.run([REX, "new", label, "--json", "--", "sh", str(script)],
                         capture_output=True, text=True, check=True).stdout
    sid = json.loads(out)["session_id"]
    panes: list[dict] = []
    try:
        for _ in range(50):
            panes = [p for p in rexio.snapshot(Host("local"))
                     if p["session_id"] == sid]
            if panes and panes[0]["records"]:
                break
            time.sleep(0.2)
        yield {"session_id": sid, "label": label, "pane": panes[0]}
    finally:
        subprocess.run([REX, "kill", sid], capture_output=True, check=False)


@pytest.fixture
def session(tmp_path: Path) -> Iterator[dict]:
    yield from start(tmp_path, AGENT)


@pytest.fixture
def gone(tmp_path: Path) -> Iterator[dict]:
    yield from start(tmp_path, GONE)


def run(capsys: pytest.CaptureFixture, *args: str) -> dict:
    code = main(list(args))
    out = capsys.readouterr().out.strip().splitlines()[-1]
    data = json.loads(out)
    assert data["ran"] is True
    return {"code": code, **data}


def test_snapshot_sees_the_agent_pane(session: dict) -> None:
    p = session["pane"]
    assert p["session"] == session["label"]
    assert p["title"] == "fp-test-pane"
    assert p["records"][0]["app"] == "claude-code"
    assert p["records"][0]["state"] == "idle"


def test_tails_reads_the_end_of_the_screen(session: dict) -> None:
    p = session["pane"]
    got = rexio.tails(Host("local"), [(p["session_id"], p["block_id"])], 5)
    assert "zebra tokenizer" in got[p["block_id"]]


def test_refresh_rank_focus_and_type(session: dict, tmp_path: Path,
                                     capsys: pytest.CaptureFixture) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n[[hosts]]\nname = "here"\n')
    rep = run(capsys, "--config", str(cfg), "refresh", "--json")
    assert rep["code"] == 0 and rep["hosts"]["here"]["ok"]

    res = run(capsys, "--config", str(cfg), "rank", "--json",
              "the zebra parser is failing on crossings")
    top = res["matches"][0]
    assert top["session_id"] == session["session_id"]
    assert top["name"] == "fp-test-pane" and res["confident"]

    f = run(capsys, "--config", str(cfg), "focus", "--json", top["id"],
            "--type", "hello  from\nrexpane")
    assert f["code"] == 0 and f["error"] is None
    assert f["window_id"].startswith("window:")
    time.sleep(0.5)
    screen = subprocess.run([REX, "capture", "-s", session["session_id"],
                             "-b", top["block_id"], "--trim"],
                            capture_output=True, text=True, check=False).stdout
    assert "hello  from rexpane" in screen


def test_focus_says_when_the_app_is_not_connected(
        session: dict, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n[[hosts]]\nname = "here"\n')
    run(capsys, "--config", str(cfg), "refresh", "--json")
    card = f"here/{session['pane']['block_id']}"
    f = run(capsys, "--config", str(cfg), "focus", "--json", card,
            "--app=Nobody’s Mac")
    assert f["code"] == 1
    assert "the Rex app Nobody’s Mac is not connected" in f["error"]


APP_FOR = """
local function check(client, session)
  local ok, got = pcall(app_for, { client_id = client }, session)
  return { ok = ok, got = got }
end
local me = rex.call("client.list", {}).clients
local app
for _, c in ipairs(me) do
  if (c.info or {}).kind == "app" and c.info.label then app = c end
end
print(rex.json.encode({ ran = true, label = app and app.info.label,
  here = check(app and app.client_id, HERE),
  away = check(app and app.client_id, "session:elsewhere"),
  unknown = check(nil, "session:elsewhere") }))
"""


def test_only_a_session_on_another_machine_needs_the_app_name(
        session: dict) -> None:
    text = rexio.lua_source("action")
    start = text.index("local function app_for")
    func = text[start:text.index("\nend\n", start) + 5]
    here = rexio.lua_string(session["session_id"])
    got = rexio.run_lua(Host("local"), func + f"local HERE = {here}\n" + APP_FOR)
    assert got["here"] == {"ok": True}
    assert not got["unknown"]["ok"]
    if got.get("label"):  # a Rex app is connected here
        assert got["away"] == {"ok": True, "got": got["label"]}


def test_an_unreachable_host_is_reported(tmp_path: Path,
                                         capsys: pytest.CaptureFixture) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n[[hosts]]\nname = "gone"\n'
                   'rex = "/nonexistent/rex"\n')
    rep = run(capsys, "--config", str(cfg), "refresh", "--json")
    assert rep["code"] == 1 and rep["hosts"]["gone"]["ok"] is False


def test_lua_file_passes_rex_config_check(tmp_path: Path,
                                          capsys: pytest.CaptureFixture) -> None:
    path = tmp_path / "rexpane.lua"
    assert main(["lua", "--install", str(path), "--type-task"]) == 0
    r = subprocess.run([REX, "config", "check", str(path)], capture_output=True,
                       text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "actions: 1" in r.stdout and "bindings: 1" in r.stdout


def test_lua_shell_quoting_survives_a_real_shell() -> None:
    from rexpane.cli import lua_text

    text = lua_text(["ssh", "h", "rexpane"], "", False)
    start = text.index("local function shell_quote")
    func = text[start:text.index("end\n", start) + 4]
    task = "it's $(touch nope); `echo hi` \"q\" & done"
    code = (func + f"local t = {rexio.lua_value(task)}\n"
            "local r = rex.exec({ 'sh', '-c', 'printf %s ' .. shell_quote(t) })\n"
            "print(rex.json.encode({ ran = true, out = r.stdout }))\n")
    assert rexio.run_lua(Host("local"), code)["out"] == task


def test_nothing_is_typed_once_the_agent_has_left(gone: dict) -> None:
    time.sleep(1.5)
    p = gone["pane"]
    with pytest.raises(rexio.RexError, match="no longer running"):
        rexio.type_text(Host("local"), p["session_id"], p["block_id"],
                        "should-not-appear", "claude-code")
    screen = subprocess.run([REX, "capture", "-s", p["session_id"], "-b",
                             p["block_id"], "--trim"], capture_output=True,
                            text=True, check=False).stdout
    assert "should-not-appear" not in screen


def test_typing_is_refused_for_another_process(session: dict) -> None:
    p = session["pane"]
    with pytest.raises(rexio.RexError, match="no longer running"):
        rexio.type_text(Host("local"), p["session_id"], p["block_id"],
                        "should-not-appear", "claude-code", pid=1)
