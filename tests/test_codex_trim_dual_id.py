"""New Codex copies must rebind both metadata identity keys when present (#275)."""

import json
import shutil
from pathlib import Path

import pytest

from claude_code_tools.trim_session import (
    trim_and_create_session,
    update_session_id_in_file,
)


@pytest.mark.parametrize("identity_keys", [("id", "session_id"), ("id",), ("session_id",)])
@pytest.mark.parametrize("operation", ["trim", "helper"])
def test_new_codex_copy_rebinds_present_identity_keys(
    tmp_path: Path, identity_keys: tuple[str, ...], operation: str
) -> None:
    old_id = "11111111-1111-4111-8111-111111111111"
    payload = {key: old_id for key in identity_keys}
    payload["cwd"] = str(tmp_path)
    source = tmp_path / "sessions/2026/11/30" / (
        f"rollout-2026-11-30T01-02-03-{old_id}.jsonl"
    )
    source.parent.mkdir(parents=True)
    records = [
        {"type": "session_meta", "payload": payload},
        {"type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Keep this question"}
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
    if operation == "trim":
        result = trim_and_create_session(
            "codex", source, None, 1000,
            output_dir=tmp_path / "copies", trim_assistant_messages=1,
        )
        assert not result["nothing_to_trim"]
        output = Path(result["output_file"])
        new_id = result["session_id"]
    else:
        new_id = "22222222-2222-4222-8222-222222222222"
        output = tmp_path / f"rollout-2026-12-02T01-02-03-{new_id}.jsonl"
        shutil.copyfile(source, output)
        update_session_id_in_file(output, new_id, "codex")
    meta = json.loads(output.read_text().splitlines()[0])["payload"]
    assert output.name.endswith(f"-{new_id}.jsonl")
    for key in ("id", "session_id"):
        if key in identity_keys:
            assert meta[key] == new_id
        else:
            assert key not in meta
    assert meta["cwd"] == str(tmp_path)
    assert source.read_bytes() == original
