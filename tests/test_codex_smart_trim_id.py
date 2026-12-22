"""The finder's smart-trim output must resume its new filename identity (#276)."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from claude_code_tools import find_codex_session as finder
from claude_code_tools import node_menu_ui


@pytest.mark.parametrize("layout", ["standalone", "dated", "explicit"])
def test_standalone_smart_trim_rebinds_legacy_codex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    """A legacy Codex trim retains its rollout format and gets a fresh UUID."""
    from claude_code_tools import smart_trim
    from claude_code_tools.session_utils import get_session_uuid

    parent = "11111111-1111-4111-8111-111111111111"
    directory = tmp_path / (
        "sessions/2025/08/27" if layout == "dated" else "backups/project/old"
    )
    directory.mkdir(parents=True)
    source = directory / f"rollout-2025-08-27T01-02-03-{parent}.jsonl"
    header = {"id": parent, "timestamp": "2025-08-27T01:02:03Z", "git": {}}
    message = {
        "type": "message", "role": "assistant",
        "content": [{"type": "output_text", "text": "X" * 8000}],
    }
    source.write_text(json.dumps(header) + "\n" + json.dumps(message) + "\n")
    dest = tmp_path / "output"
    args = ["--output-dir", str(dest)] if layout == "explicit" else []
    monkeypatch.setattr(sys, "argv", ["smart-trim", str(source), *args])
    monkeypatch.setattr(
        smart_trim, "identify_trimmable_lines_cli",
        lambda *args, **kwargs: [(1, "long output", "text")],
    )
    smart_trim.main()
    (output,) = set(tmp_path.rglob("*.jsonl")) - {source}
    if layout == "standalone":
        assert output.parent == source.parent
    else:
        root = dest if layout == "explicit" else tmp_path / "sessions"
        year, month, day = output.name.removeprefix("rollout-")[:10].split("-")
        assert output.parent == root / year / month / day
    copied = json.loads(output.read_text().splitlines()[0])
    assert copied["id"] == get_session_uuid(output.name) != parent
    assert output.name.startswith("rollout-")
    assert copied["trim_metadata"]["trim_params"]["cli_type"] == "codex"
    assert copied["trim_metadata"]["stats"]["num_lines_trimmed"] == 1


def test_clone_adds_primary_id_to_header_without_identity(tmp_path: Path) -> None:
    """A copy of an ID-less session stores its new filename UUID in the header."""
    from claude_code_tools.session_utils import get_session_uuid

    parent = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{parent}.jsonl"
    header = {"type": "session_meta", "payload": {"cwd": str(tmp_path)}}
    source.write_text(json.dumps(header) + "\n")
    finder.clone_session(str(source), parent, str(tmp_path), shell_mode=True)
    (clone,) = set(tmp_path.glob("*.jsonl")) - {source}
    clone_id = get_session_uuid(clone.name)
    assert clone_id and clone_id != parent
    assert json.loads(clone.read_text())["payload"] == {
        "cwd": str(tmp_path), "id": clone_id,
    }
    assert json.loads(source.read_text()) == header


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


def test_smart_trim_instructions_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CLI reports a refused copy while the interactive handler can return."""
    from click.testing import CliRunner
    from claude_code_tools.aichat import main

    owner = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-12-05T00-00-00-{owner}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"cwd": str(tmp_path)}},
        {"type": "session_meta", "payload": {
            "id": "22222222-2222-4222-8222-222222222222",
        }},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "x" * 8000}],
        }},
    ]
    original = "".join(json.dumps(row) + "\n" for row in rows)
    source.write_text(original)
    monkeypatch.setattr(finder, "is_claude_cli_available", lambda: False)
    monkeypatch.setattr(
        finder, "identify_trimmable_lines_cli", lambda *a, **kw: [(2, "long", "text")]
    )
    result = CliRunner().invoke(main, [
        "--claude-home", str(tmp_path), "--codex-home", str(tmp_path),
        "smart-trim", str(source), "-i", "Trim long outputs",
    ], catch_exceptions=False)
    assert "Cannot identify the owning Codex" in result.output
    assert result.exit_code == 1
    assert finder.handle_smart_trim_resume_codex(
        {"file_path": str(source), "cwd": str(tmp_path), "session_id": owner}, tmp_path
    ) is None
    assert list(tmp_path.rglob("*.jsonl")) == [source]
    assert source.read_text() == original
