"""Export and rollover read a paginated Codex session's full history.

Reuses the real tmp Codex home chain fixture from
tests/test_codex_history_chain.py (base + 2 segments; the base holds
an ABANDONED turn past the offset its child inherits). No mocks.
"""

import io
import json
import os
from pathlib import Path

import pytest

from claude_code_tools.codex_continue import (
    CODEX_HISTORY_SEGMENT,
    expand_codex_history_files,
)
from claude_code_tools.codex_history_chain import CodexHistoryChainError
from claude_code_tools.export_all import (
    export_single_session,
    find_all_codex_sessions,
    needs_export,
)
from claude_code_tools.export_codex_session import (
    export_session_programmatic,
    export_session_to_markdown,
    resolve_session_path,
)
from claude_code_tools.export_session import (
    export_with_yaml_frontmatter,
    extract_session_metadata,
)
from tests.test_codex_history_chain import (  # noqa: F401
    SEG1,
    SEG2,
    SESSION,
    chain,
)


def _export_text(session_file: Path) -> str:
    """Export a session to markdown text."""
    out = io.StringIO()
    export_session_to_markdown(session_file, out)
    return out.getvalue()


def _break(chain: dict) -> None:  # noqa: F811
    """Remove the middle segment so the chain cannot be resolved."""
    chain["seg1"].unlink()


def test_export_reads_whole_chain(chain: dict) -> None:  # noqa: F811
    """Exporting the base includes every segment, minus abandoned bytes."""
    text = _export_text(chain["base"])
    order = ["BASE question one", "SEG1 question two", "SEG2 final question"]
    positions = [text.index(t) for t in order]
    assert positions == sorted(positions)
    assert "ABANDONED" not in text


def test_export_non_paginated_unchanged(tmp_path: Path) -> None:
    """A plain rollout exports exactly its own lines."""
    rollout = tmp_path / ".codex/sessions/2026/01/01" / (
        f"rollout-2026-01-01T00-00-00-{SESSION}.jsonl"
    )
    rollout.parent.mkdir(parents=True)
    records = [
        {"type": "session_meta", "payload": {"id": SESSION, "cwd": "/x"}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "hello there"}]}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "hi back"}]}},
    ]
    rollout.write_text("".join(json.dumps(r) + "\n" for r in records))
    assert _export_text(rollout) == "> hello there\n\n⏺ hi back\n\n"


def test_resolve_session_path_returns_base(chain: dict) -> None:  # noqa: F811
    """Ids and segment paths resolve to the base file, never a segment."""
    home = str(chain["home"])
    assert resolve_session_path(SESSION, codex_home=home) == chain["base"]
    assert resolve_session_path(SEG2, codex_home=home) == chain["base"]
    assert resolve_session_path(str(chain["seg1"])) == chain["base"]
    assert resolve_session_path(str(chain["base"])) == chain["base"]


def test_programmatic_export_full_chain(chain: dict) -> None:  # noqa: F811
    """The programmatic export (by id) writes the whole history."""
    out = chain["tmp"] / "out.txt"
    result = export_session_programmatic(
        SESSION, output_path=out, codex_home=str(chain["home"])
    )
    text = result.read_text()
    assert "SEG2 final question" in text
    assert "ABANDONED" not in text


def test_broken_chain_raises_before_output(chain: dict) -> None:  # noqa: F811
    """A broken chain raises and leaves no partial export file."""
    _break(chain)
    out = chain["tmp"] / "out.txt"
    with pytest.raises(CodexHistoryChainError, match=SEG1):
        export_session_programmatic(str(chain["base"]), output_path=out)
    assert not out.exists()
    with pytest.raises(CodexHistoryChainError):
        _export_text(chain["base"])


def test_metadata_spans_chain(chain: dict) -> None:  # noqa: F811
    """Metadata's last message, modified time and line count span the chain."""
    meta = extract_session_metadata(chain["base"], "codex")
    assert meta["session_id"] == SESSION
    assert meta["file_path"] == str(chain["base"].absolute())
    assert meta["first_user_msg"]["content"] == "BASE question one"
    assert meta["last_msg"]["content"] == "SEG2 final answer"
    assert meta["modified"] == "2026-11-30T02:27:15.000Z"
    # 3 kept base lines + 2 + 2 segment lines (segment metas dropped).
    assert meta["lines"] == 7


def test_yaml_export_full_chain_and_broken(chain: dict) -> None:  # noqa: F811
    """YAML export carries the full history; a broken chain raises."""
    out = chain["tmp"] / "yaml.txt"
    export_with_yaml_frontmatter(chain["base"], out, agent="codex")
    text = out.read_text()
    assert "SEG2 final question" in text
    assert "ABANDONED" not in text
    _break(chain)
    out2 = chain["tmp"] / "yaml2.txt"
    with pytest.raises(CodexHistoryChainError):
        export_with_yaml_frontmatter(chain["base"], out2, agent="codex")
    assert not out2.exists()


def test_export_all_uses_base_and_newest_mtime(
    chain: dict,  # noqa: F811
) -> None:
    """export-all lists only the base and re-exports on segment growth."""
    assert find_all_codex_sessions(chain["home"]) == [chain["base"]]
    result = export_single_session(chain["base"], agent="codex")
    assert result["status"] == "exported", result
    export_file = result["export_file"]
    assert "SEG2 final question" in export_file.read_text()

    # Base older than the export, newest segment newer: still stale.
    stamp = export_file.stat().st_mtime
    os.utime(chain["base"], (stamp - 100, stamp - 100))
    os.utime(chain["seg2"], (stamp + 100, stamp + 100))
    assert needs_export(chain["base"], export_file)
    os.utime(chain["seg2"], (stamp - 100, stamp - 100))
    assert not needs_export(chain["base"], export_file)


def test_export_all_broken_chain_reports_error(
    chain: dict,  # noqa: F811
) -> None:
    """A broken chain is reported as a failed export, not skipped."""
    _break(chain)
    result = export_single_session(chain["base"], agent="codex", force=True)
    assert result["status"] == "failed"
    assert SEG1 in result["error"]


def test_rollover_lists_every_rollout(chain: dict) -> None:  # noqa: F811
    """Rollover expands a paginated session into its chain's files."""
    plain = chain["tmp"] / "claude-session.jsonl"
    plain.write_text("{}\n")
    expanded = expand_codex_history_files(
        [(plain, "original"), (chain["base"], "continued")]
    )
    assert expanded == [
        (plain, "original"),
        (chain["base"], "continued"),
        (
            chain["seg1"],
            CODEX_HISTORY_SEGMENT
            + " (inherits only lines 1-3 of the previous file)",
        ),
        (chain["seg2"], CODEX_HISTORY_SEGMENT),
    ]
    # Re-expanding an already expanded list repeats nothing.
    assert expand_codex_history_files(expanded) == expanded


def test_rollover_broken_chain_raises(chain: dict) -> None:  # noqa: F811
    """Rollover refuses a broken chain instead of a partial history."""
    _break(chain)
    with pytest.raises(CodexHistoryChainError):
        expand_codex_history_files([(chain["base"], "original")])
