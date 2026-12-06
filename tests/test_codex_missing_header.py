"""A copied Codex transcript needs an owning header before it can be resumed."""

import json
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
