"""Exercise multimodal Codex rollouts through the Markdown exporter."""

import io
import json
from pathlib import Path

import pytest

from claude_code_tools.export_codex_session import export_session_to_markdown

IMAGE = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
TEXT = {"type": "input_text", "text": "compare"}


def export(tmp_path: Path, **payload: object) -> tuple[str, dict]:
    session = tmp_path / "rollout-test.jsonl"
    item = {"type": "response_item", "payload": payload}
    session.write_text(json.dumps(item) + "\n", encoding="utf-8")
    stream = io.StringIO()
    stats = export_session_to_markdown(session, stream)
    return stream.getvalue(), stats


def test_image_only_prompt(tmp_path: Path) -> None:
    text, stats = export(tmp_path, type="message", role="user", content=[IMAGE])
    assert text == "> [Image]\n\n"
    assert stats["user_messages"] == 1


def test_interleaved_prompt(tmp_path: Path) -> None:
    content = [IMAGE, TEXT, {"type": "image", "source": {"data": "AAAA"}}]
    text, stats = export(tmp_path, type="message", role="user", content=content)
    assert text == "> [Image]\n\n> compare\n\n> [Image]\n\n"
    assert stats["user_messages"] == 3


@pytest.mark.parametrize("kind", ["function_call_output", "custom_tool_call_output"])
def test_multimodal_result(tmp_path: Path, kind: str) -> None:
    blocks = [TEXT, IMAGE, {"type": "text", "text": "a\nb"}]
    text, stats = export(tmp_path, type=kind, output=blocks)
    assert text == "  ⎿  compare\n     [Image]\n     a\n     b\n\n"
    assert stats["tool_results"] == 1


def test_wrapped_image_result(tmp_path: Path) -> None:
    output = json.dumps({"output": [IMAGE], "metadata": {"exit_code": 0}})
    text, _ = export(tmp_path, type="function_call_output", output=output)
    assert text == "  ⎿  [Image]\n\n"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ([], "(No content)"),
        ("not json", "not json"),
        (json.dumps([TEXT]), json.dumps([TEXT])),
        (json.dumps({"output": "done"}), "done"),
        ([{"type": "future"}, IMAGE], "{'type': 'future'}\n     [Image]"),
    ],
)
def test_legacy_and_unknown_results(
    tmp_path: Path, output: object, expected: str
) -> None:
    text, _ = export(tmp_path, type="function_call_output", output=output)
    assert text == f"  ⎿  {expected}\n\n"


@pytest.mark.parametrize("kind", ["function_call_output", "custom_tool_call_output"])
@pytest.mark.parametrize("output", ["1" * 5000, "[" * 20000 + "]" * 20000],
                         ids=["large-integer", "deep-array"])
def test_preserve_literal_tool_output(tmp_path: Path, kind: str, output: str) -> None:
    """Preserve command output that exceeds JSON decoder limits."""
    text, _ = export(tmp_path, type=kind, output=output)
    assert text == f"  ⎿  {output}\n\n"


def test_command_image_metadata(tmp_path: Path) -> None:
    """Keep filenames in JSON output that contains no image content."""
    records = [{"type": "image", "source": "plot.png", "data": None}]
    text, _ = export(tmp_path, type="function_call_output",
                     output=json.dumps({"output": records}))
    assert text == f"  ⎿  {records}\n\n"
    text, _ = export(tmp_path, type="function_call_output",
                     output=json.dumps({"output": [*records, IMAGE]}))
    assert text == f"  ⎿  {records[0]}\n     [Image]\n\n"
    records_with_ids = [{"type": "text", "text": "sample", "id": 42}]
    text, _ = export(tmp_path, type="function_call_output",
                     output=json.dumps({"output": records_with_ids}))
    assert text == f"  ⎿  {records_with_ids}\n\n"
    dimensions = {"type": "image", "source": "plot.png", "data": {"width": 100}}
    mixed = [dimensions, *records_with_ids, IMAGE]
    text, _ = export(tmp_path, type="function_call_output",
                     output=json.dumps({"output": mixed}))
    assert text == f"  ⎿  {dimensions}\n     {records_with_ids[0]}\n     [Image]\n\n"
