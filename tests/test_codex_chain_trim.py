"""Trim and smart-trim of paginated Codex sessions (issue #274).

A paginated session is trimmed as its whole history chain (base to
newest, offsets respected) and written out as ONE ordinary rollout
whose session_meta carries no chain keys. Uses the real tmp Codex
home built by the ``chain`` fixture; no mocks.
"""

import json
from pathlib import Path

import pytest

from claude_code_tools.codex_history_chain import (
    CodexHistoryChainError,
    is_codex_segment_file,
    resolve_codex_history,
)
from claude_code_tools.smart_trim import trim_lines
from claude_code_tools.trim_in_place import trim_session_in_place
from claude_code_tools.trim_session import trim_and_create_session
from claude_code_tools.trim_session_codex import (
    build_tool_name_mapping,
    read_session_lines,
)
from tests.test_codex_history_chain import (  # noqa: F401
    FORK,
    SEG2,
    SESSION,
    _line,
    _meta,
    _msg,
    _rollout,
    _write,
    chain,
)

BIG = "X" * 5000


def _tool_call(call_id: str) -> bytes:
    """Build a function_call line."""
    return _line(
        {
            "timestamp": "2026-11-30T02:27:12.000Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "shell",
                "call_id": call_id,
                "arguments": "{}",
            },
        }
    )


def _tool_output(call_id: str, text: str) -> bytes:
    """Build a function_call_output line (double-JSON encoded)."""
    return _line(
        {
            "timestamp": "2026-11-30T02:27:13.000Z",
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps({"output": text, "metadata": {}}),
            },
        }
    )


def _append(path: Path, *parts: bytes) -> None:
    """Append lines to the live (newest) rollout of the chain."""
    with open(path, "ab") as f:
        f.write(b"".join(parts))


def _records(path: Path) -> list[dict]:
    """Parse every line of a written rollout."""
    return [json.loads(ln) for ln in path.read_text().splitlines()]


def _texts(records: list[dict]) -> list[str]:
    """Message texts of the parsed records, in order."""
    return [
        r["payload"]["content"][0]["text"]
        for r in records
        if r.get("type") == "response_item"
        and r["payload"].get("type") == "message"
    ]


def _outputs(records: list[dict]) -> list[str]:
    """Decoded tool outputs of the parsed records, in order."""
    return [
        json.loads(r["payload"]["output"])["output"]
        for r in records
        if r.get("type") == "response_item"
        and r["payload"].get("type") == "function_call_output"
    ]


def _assert_single_flat_rollout(path: Path, records: list[dict]) -> dict:
    """Check the output is one non-paginated rollout; return its meta."""
    assert not is_codex_segment_file(path)
    assert not resolve_codex_history(path).is_paginated
    metas = [r for r in records if r.get("type") == "session_meta"]
    assert len(metas) == 1 and records[0] is metas[0]
    payload = metas[0]["payload"]
    assert "history_base" not in payload
    assert "history_mode" not in payload
    return payload


def test_reader_yields_whole_chain(chain: dict) -> None:
    """The trim reader spans every link and drops the abandoned turn."""
    lines = read_session_lines(chain["base"])
    texts = _texts([json.loads(ln) for ln in lines])
    assert texts == [
        "BASE question one", "BASE answer one",
        "SEG1 question two", "SEG1 answer two",
        "SEG2 final question", "SEG2 final answer",
    ]
    assert "ABANDONED" not in "".join(lines)
    assert read_session_lines(chain["seg1"]) == lines


def test_trim_writes_one_flat_rollout_of_full_chain(chain: dict) -> None:
    """Trim reads base->newest and writes one ordinary rollout."""
    _append(chain["seg2"], _tool_call("c1"), _tool_output("c1", BIG))
    assert build_tool_name_mapping(chain["base"]) == {"c1": "shell"}

    result = trim_and_create_session(
        "codex", chain["base"], None, 500, min_token_savings=0
    )
    out = Path(result["output_file"])
    assert out.is_relative_to(chain["home"] / "sessions")
    records = _records(out)
    payload = _assert_single_flat_rollout(out, records)
    assert payload["id"] == result["session_id"]
    assert payload["cwd"] == str(chain["tmp"] / "proj")
    assert records[0]["trim_metadata"]["parent_file"] == str(chain["base"])

    assert _texts(records)[-2:] == ["SEG2 final question", "SEG2 final answer"]
    assert "BASE question one" in _texts(records)[0]
    assert "ABANDONED" not in out.read_text()
    (output,) = _outputs(records)
    assert len(output) < len(BIG) and result["num_tools_trimmed"] == 1
    assert str(chain["base"]) in output
    assert "full paginated history" in output


def test_trim_keep_last_counts_turns_across_chain(chain: dict) -> None:
    """keep_last finds the last user turn in the newest segment."""
    _append(chain["seg2"], _tool_call("c1"), _tool_output("c1", BIG))
    result = trim_and_create_session(
        "codex", chain["base"], None, 500, min_token_savings=0, keep_last=1
    )
    (output,) = _outputs(_records(Path(result["output_file"])))
    assert output == BIG and result["num_tools_trimmed"] == 0


def test_trim_paginated_fork_strips_inherited_base(chain: dict) -> None:
    """A fork's own meta (with history_base) is flattened too."""
    fork = _rollout(chain["home"], "2026/11/20", "10-00-00", FORK)
    _write(
        fork,
        _meta("/fork/cwd", (SEG2, chain["seg2"].stat().st_size), sid=FORK),
        _msg("user", "FORK question"),
    )
    result = trim_and_create_session(
        "codex", fork, None, 500, min_token_savings=0
    )
    out = Path(result["output_file"])
    records = _records(out)
    payload = _assert_single_flat_rollout(out, records)
    assert payload["cwd"] == "/fork/cwd"
    assert _texts(records)[-1] == "FORK question"
    assert "SEG2 final answer" in _texts(records)


def test_smart_trim_lines_index_the_full_chain(chain: dict) -> None:
    """Smart-trim line indices address the chain, not the base file."""
    _append(chain["seg2"], _tool_call("c1"), _tool_output("c1", BIG))
    lines = read_session_lines(chain["base"])
    idx = len(lines) - 1
    out = chain["tmp"] / "out" / "rollout-2026-11-30T03-00-00-x.jsonl"
    out.parent.mkdir()
    stats = trim_lines(chain["base"], [idx], out)
    assert stats["num_lines_trimmed"] == 1
    records = _records(out)
    assert len(records) == len(lines)
    _assert_single_flat_rollout(out, records)
    assert _texts(records)[-1] == "SEG2 final answer"
    assert "ABANDONED" not in out.read_text()
    trimmed = records[idx]["payload"]["output"]
    assert len(trimmed) < len(BIG) and "full paginated history" in trimmed


def test_broken_chain_fails_without_output(chain: dict) -> None:
    """A missing link raises; neither trim writes a partial file."""
    chain["seg1"].unlink()
    before = set(chain["home"].rglob("*.jsonl"))
    with pytest.raises(CodexHistoryChainError):
        trim_and_create_session("codex", chain["base"], None, 500)
    out = chain["tmp"] / "smart.jsonl"
    with pytest.raises(CodexHistoryChainError):
        trim_lines(chain["base"], [1], out)
    assert set(chain["home"].rglob("*.jsonl")) == before
    assert not out.exists()


def test_non_paginated_rollout_read_unchanged(tmp_path: Path) -> None:
    """A single-file rollout is read and copied exactly as before."""
    path = _rollout(tmp_path / ".codex", "2026/11/07", "07-58-09", SESSION)
    _write(path, _meta("/p", None), _msg("user", "only question"))
    assert read_session_lines(path) == path.read_text().splitlines(True)
    result = trim_and_create_session(
        "codex", path, None, 500, min_token_savings=0
    )
    payload = _records(Path(result["output_file"]))[0]["payload"]
    # Not a chain: the meta is copied as-is (only the id changes).
    assert payload["history_mode"] == "paginated"


@pytest.mark.parametrize("link", ["base", "seg1", "seg2"])
def test_trim_in_place_refuses_paginated_codex(chain: dict, link: str) -> None:
    """In-place trim never rewrites any link of a Codex chain."""
    files = {p: p.read_bytes() for p in chain["home"].rglob("*.jsonl")}
    with pytest.raises(ValueError, match="only supports Claude"):
        trim_session_in_place(chain[link], threshold=10)
    assert {p: p.read_bytes() for p in chain["home"].rglob("*.jsonl")} == files
