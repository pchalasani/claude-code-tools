"""The command line, on a card store written by hand."""

import json
from pathlib import Path

import pytest

from findpane.cards import Card, Store
from findpane.cli import lua_text, main


def card(host: str, summary: str) -> Card:
    return Card(id=f"{host}/block:1", host=host, session_id="session:1",
                session="s", window_id="window:1", block_id="block:1",
                label="shell", title="payroll", cwd="/x", app="codex",
                state="idle", status_at="t", summary=summary)


def test_cards_of_unconfigured_hosts_are_not_ranked(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    Store(tmp_path / "cards.json").save({"gone/block:1": card("gone", "salary")})
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n[[hosts]]\nname = "here"\n')
    assert main(["--config", str(cfg), "rank", "--json", "salary payroll"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ran"] and out["matches"] == []


def test_lua_quotes_arguments_only_for_ssh() -> None:
    assert "local QUOTE = true" in lua_text(["ssh", "moby", "findpane"], "", False)
    assert "local QUOTE = false" in lua_text(["/usr/bin/findpane"], "", False)
    assert "@" not in lua_text(["findpane"], "cmd+j", True).replace(
        '"@new"', "")


def test_a_task_that_looks_like_an_option(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n')
    assert main(["--config", str(cfg), "rank", "--json", "--", "--help"]) == 0
    assert json.loads(capsys.readouterr().out)["ran"] is True


def fake_rex(tmp_path: Path, output: str) -> str:
    exe = tmp_path / "rex"
    exe.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
    exe.chmod(0o755)
    return str(exe)


def test_a_snapshot_without_panes_is_an_error(tmp_path: Path) -> None:
    from findpane import rexio
    from findpane.config import Host

    with pytest.raises(rexio.RexError):
        rexio.snapshot(Host("x", rex=fake_rex(tmp_path, '{"ran": true}')))
    assert rexio.snapshot(
        Host("x", rex=fake_rex(tmp_path, '{"ran": true, "panes": {}}'))) == []


def test_lua_keeps_unicode_and_the_config_path(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    text = lua_text(["/Users/André/bin/findpane", "a]]b"], "cmd+j", False)
    assert "/Users/André/bin/findpane" in text and "a]]b" in text
    cfg = tmp_path / "my.toml"
    cfg.write_text("")
    assert main(["--config", str(cfg), "lua"]) == 0
    assert str(cfg.resolve()) in capsys.readouterr().out


def test_lua_strings_round_trip_through_rex() -> None:
    import os
    import shutil
    import subprocess

    from findpane.rexio import lua_string

    if not shutil.which("rex") or not os.environ.get("REX_SERVER"):
        pytest.skip("no Rex server here")
    for s in ["André", "a]]b", "x]", "]=]", "\nlead", "q'\"\\"]:
        code = f"print(rex.json.encode({{ v = {lua_string(s)} }}))"
        out = subprocess.run(["rex", "do", "-e", code], capture_output=True,
                             text=True, check=True).stdout
        assert json.loads(out)["v"] == s


def test_blurb_takes_the_latest_line_of_a_raw_screen() -> None:
    from findpane.cli import blurb

    raw = card("h", "old command here\n> \nlatest real output line\n⏵⏵ on")
    assert blurb(raw) == "latest real output line"
    summed = card("h", "The point of it\nmore detail here")
    summed.summarized = True
    assert blurb(summed) == "The point of it"


@pytest.mark.parametrize("bad", ["-1", "0", "nan", "inf", "soon"])
def test_watch_needs_a_positive_interval(bad: str) -> None:
    with pytest.raises(SystemExit):
        main(["refresh", "--watch", bad])


def test_focus_on_a_removed_host_answers_in_json(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    Store(tmp_path / "cards.json").save({"gone/block:1": card("gone", "x")})
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'state_dir = "{tmp_path}"\n')
    assert main(["--config", str(cfg), "focus", "--json", "gone/block:1"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ran"] and "gone" in out["error"]


def test_lua_command_honours_shell_quoting(capsys: pytest.CaptureFixture) -> None:
    assert main(["lua", "--command", '"/Users/me/My Tools/findpane" --x']) == 0
    out = capsys.readouterr().out
    assert "/Users/me/My Tools/findpane]" in out and '"/Users' not in out
