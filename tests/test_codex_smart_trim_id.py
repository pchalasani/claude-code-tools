"""The finder's smart-trim output must resume its new filename identity (#276)."""

import json
from pathlib import Path
from typing import Any

import pytest

from claude_code_tools import find_codex_session as finder
from claude_code_tools import node_menu_ui


@pytest.mark.parametrize("action", ["resume", "cancel"])
def test_smart_trim_updates_output_identity_before_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    old_id = "11111111-1111-4111-8111-111111111111"
    codex_home = tmp_path / ".codex"
    source = codex_home / "sessions/2026/11/30" / (
        f"rollout-2026-11-30T01-02-03-{old_id}.jsonl"
    )
    source.parent.mkdir(parents=True)
    records = [
        {"type": "session_meta", "payload": {
            "id": old_id, "session_id": old_id, "cwd": str(tmp_path),
        }},
        {"type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Retain this user question"}
            ]
        }},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "X" * 8000}
            ]
        }},
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in records))
    original = source.read_bytes()
    captured = {}
    resumed = []
    monkeypatch.setattr(finder, "is_claude_cli_available", lambda: False)
    monkeypatch.setattr(finder, "identify_trimmable_lines_cli", lambda *a, **kw: [
        (2, "long expendable output", "long output")
    ])

    def confirm(**kwargs: Any) -> str:
        captured.update(kwargs)
        output = Path(kwargs["output_file"])
        output_rows = [json.loads(line) for line in output.read_text().splitlines()]
        new_id = kwargs["new_session_id"]
        assert new_id != old_id
        assert output.name.endswith(f"-{new_id}.jsonl")
        assert output_rows[0]["payload"]["id"] == new_id
        assert output_rows[0]["payload"]["session_id"] == new_id
        assert kwargs["lines_trimmed"] == 1
        assert kwargs["tokens_saved"] >= 300
        return action

    monkeypatch.setattr(node_menu_ui, "run_trim_confirm_ui", confirm)
    monkeypatch.setattr(
        finder, "resume_session", lambda sid, cwd: resumed.append((sid, cwd))
    )
    result = finder.handle_smart_trim_resume_codex({
        "session_id": old_id, "file_path": str(source), "cwd": str(tmp_path)
    }, codex_home)
    assert captured
    new_id = captured["new_session_id"]
    output = Path(captured["output_file"])
    assert output.exists()
    assert source.read_bytes() == original
    # Assertions in the confirmation callback can be caught by the handler;
    # assert the actual file again after it returns.
    output_meta = json.loads(output.read_text().splitlines()[0])["payload"]
    assert output_meta["id"] == new_id
    assert output_meta["session_id"] == new_id
    if action == "resume":
        assert result is None
        assert resumed == [(new_id, str(tmp_path))]
        history_path = codex_home / "history.jsonl"
        history = [json.loads(line) for line in history_path.read_text().splitlines()]
        assert history[-1]["session_id"] == new_id
    else:
        assert result == "back"
        assert resumed == []
        assert not (codex_home / "history.jsonl").exists()
