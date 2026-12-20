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
