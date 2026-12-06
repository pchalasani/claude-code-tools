"""A copied Codex transcript needs an owning header before it can be resumed."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from claude_code_tools.find_codex_session import clone_session
from claude_code_tools.trim_session import trim_and_create_session


@pytest.mark.parametrize("operation", ["clone", "trim"])
def test_headerless_rollout_refuses_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], operation: str
) -> None:
    """Preserve the original and leave no resumable copy when its header is absent."""
    session_id = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-12-05T00-00-00-{session_id}.jsonl"
    original = json.dumps({
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "x" * 8000}],
        },
    })
    source.write_text(original)
    if operation == "clone":
        clone_session(str(source), session_id, str(tmp_path), shell_mode=True)
        captured = capsys.readouterr()
        assert "codex resume" not in captured.out
        assert "header" in (captured.err + captured.out).lower()
    else:
        with pytest.raises(ValueError, match="(?i)header"):
            trim_and_create_session(
                "codex", source, None, 1000, tmp_path, trim_assistant_messages=1
            )
    assert list(tmp_path.rglob("*.jsonl")) == [source]
    assert source.read_text() == original


@pytest.mark.parametrize("headerless", [True, False])
def test_cli_clone_refusal_exits_unsuccessfully(
    tmp_path: Path, headerless: bool
) -> None:
    """Both refusal cases return a failing shell status and preserve the source."""
    owner = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-12-05T00-00-00-{owner}.jsonl"
    if headerless:
        rows = [{"type": "response_item", "payload": {"type": "message"}}]
    else:
        rows = [
            {"type": "session_meta", "payload": {"cwd": str(tmp_path)}},
            {"type": "session_meta", "payload": {
                "id": "22222222-2222-4222-8222-222222222222",
            }},
        ]
    original = "".join(json.dumps(row) + "\n" for row in rows)
    source.write_text(original)
    result = subprocess.run(
        [
            sys.executable, "-m", "claude_code_tools.aichat",
            "--codex-home", str(tmp_path), "--claude-home", str(tmp_path),
            "clone", str(source),
        ],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert "Cannot identify the owning Codex" in result.stderr
    assert result.returncode == 1
    assert list(tmp_path.glob("*.jsonl")) == [source]
    assert source.read_text() == original


def test_failed_clone_removes_unreadable_copy(tmp_path: Path) -> None:
    """A later undecodable record must not leave a clone with the source UUID."""
    owner = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-12-05T00-00-00-{owner}.jsonl"
    header = json.dumps({"type": "session_meta", "payload": {"id": owner}})
    original = header.encode() + b"\n" + b"{}\n" * 5000 + b"\xff\n"
    source.write_bytes(original)

    assert clone_session(str(source), owner, str(tmp_path), shell_mode=True) is False
    assert list(tmp_path.glob("*.jsonl")) == [source]
    assert source.read_bytes() == original
