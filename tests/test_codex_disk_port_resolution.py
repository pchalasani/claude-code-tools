"""Port a single-ID revert through its stable thread ID without a usable index."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_code_tools.aichat import main
from tests.test_port_session import _msg, _resp, _session_meta, write_rollout_lines


@pytest.mark.parametrize("damaged_index", [False, True], ids=["missing", "damaged"])
def test_port_stable_id_after_single_id_revert(
    tmp_path: Path, damaged_index: bool
) -> None:
    """A lone revert's filename carries the rollout ID and its header the thread ID."""
    codex_home = tmp_path / "codex"
    claude_home = tmp_path / "claude"
    claude_home.mkdir()
    stable_id = "7214147a-55e6-452f-9370-1154d8e1aac1"
    rollout_id = "12b3ba25-eda9-4c55-bdc0-ad17e98d2637"
    meta = json.loads(_session_meta(0, stable_id, str(tmp_path)))
    meta["payload"]["history_mode"] = "paginated"
    text = "First question after reverting the thread"
    write_rollout_lines(
        codex_home, rollout_id, [json.dumps(meta), _resp(1, _msg("user", text))]
    )
    if damaged_index:
        (codex_home / "state_5.sqlite").write_bytes(b"damaged SQLite database")

    result = CliRunner().invoke(
        main,
        ["port", stable_id, "--codex-home", str(codex_home),
         "--claude-home", str(claude_home)],
    )

    assert result.exit_code == 0, result.output
    output, = claude_home.rglob("*.jsonl")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["message"]["content"][0]["text"] == text
