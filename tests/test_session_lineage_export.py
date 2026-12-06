"""On-demand lineage export dispatches Codex rollouts to export_codex_session (#277)."""

import json
from pathlib import Path

import pytest

from claude_code_tools.session_lineage import (
    _export_session_on_demand,
    get_continuation_lineage,
)
from tests.test_codex_history_chain import (  # noqa: F401
    SEG1,
    SESSION,
    chain,
)


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r) + "\n" for r in records),
        encoding="utf-8",
    )


def _codex_rollout_records(
    session_id: str,
    cwd: Path,
    user_text: str,
    assistant_text: str,
    extra_header: dict | None = None,
) -> list[dict]:
    header: dict = {
        "type": "session_meta",
        "payload": {"id": session_id, "cwd": str(cwd)},
    }
    if extra_header:
        header.update(extra_header)
    return [
        header,
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": user_text}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": assistant_text}],
            },
        },
    ]


def test_export_session_on_demand_codex_rollout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Codex rollout outside ~/.codex exports its messages via the Codex exporter."""
    monkeypatch.chdir(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    rollout = tmp_path / "custom-home" / (
        "rollout-2026-01-01T00-00-00-11111111-1111-4111-8111-111111111111.jsonl"
    )
    _write_jsonl(
        rollout,
        _codex_rollout_records(
            "11111111-1111-4111-8111-111111111111",
            project_dir,
            "Explain the lineage bug",
            "Codex rollouts need export_codex_session.",
        ),
    )

    exported = _export_session_on_demand(rollout)

    assert exported is not None
    assert exported.exists()
    assert exported.parent == project_dir / "exported-sessions" / "codex"
    text = exported.read_text(encoding="utf-8")
    assert "> Explain the lineage bug" in text
    assert "⏺ Codex rollouts need export_codex_session." in text


def test_get_continuation_lineage_exports_trimmed_codex_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tracing a Codex lineage with export_missing=True exports trimmed rollouts."""
    monkeypatch.chdir(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    sessions_dir = tmp_path / ".codex" / "sessions" / "2026" / "11" / "30"

    original = sessions_dir / (
        "rollout-2026-11-30T01-00-00-11111111-1111-4111-8111-111111111111.jsonl"
    )
    trimmed = sessions_dir / (
        "rollout-2026-11-30T02-00-00-22222222-2222-4222-8222-222222222222.jsonl"
    )
    continued = sessions_dir / (
        "rollout-2026-11-30T03-00-00-33333333-3333-4333-8333-333333333333.jsonl"
    )
    continued_export = project_dir / "exported-sessions" / "codex" / "continued.txt"
    continued_export.parent.mkdir(parents=True, exist_ok=True)
    continued_export.write_text("> prior export\n", encoding="utf-8")

    _write_jsonl(
        original,
        _codex_rollout_records(
            "11111111-1111-4111-8111-111111111111",
            project_dir,
            "Original prompt",
            "Original reply",
        ),
    )
    _write_jsonl(
        trimmed,
        _codex_rollout_records(
            "22222222-2222-4222-8222-222222222222",
            project_dir,
            "Trimmed Codex question",
            "Trimmed Codex answer",
            extra_header={"trim_metadata": {"parent_file": str(original)}},
        ),
    )
    _write_jsonl(
        continued,
        _codex_rollout_records(
            "33333333-3333-4333-8333-333333333333",
            project_dir,
            "Continued question",
            "Continued answer",
            extra_header={
                "continue_metadata": {
                    "parent_session_file": str(trimmed),
                    "exported_chat_log": str(continued_export),
                }
            },
        ),
    )

    lineage = get_continuation_lineage(continued, export_missing=True)

    assert len(lineage) == 2
    trimmed_node, continued_node = lineage
    assert trimmed_node.session_file == trimmed
    assert trimmed_node.derivation_type == "trimmed"
    assert trimmed_node.exported_file is not None
    assert trimmed_node.exported_file.exists()
    text = trimmed_node.exported_file.read_text(encoding="utf-8")
    assert "> Trimmed Codex question" in text
    assert "⏺ Trimmed Codex answer" in text
    assert continued_node.parent is trimmed_node


def test_export_session_on_demand_paginated_codex_chain(
    chain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On-demand export of a paginated Codex rollout includes every segment."""
    # Point cwd to tmp_path so default_export_path writes inside the fixture dir
    monkeypatch.chdir(chain["tmp"])
    # Rewrite base cwd from "/proj" to chain["tmp"] while preserving byte length
    # isn't needed if we monkeypatch default_export_path or use chain["tmp"].
    base_export = chain["tmp"] / "exported-sessions" / "codex" / (
        chain["base"].stem + ".txt"
    )
    monkeypatch.setattr(
        "claude_code_tools.export_codex_session.default_export_path",
        lambda session_file, agent: base_export,
    )

    exported = _export_session_on_demand(chain["base"])

    assert exported == base_export
    text = exported.read_text(encoding="utf-8")
    assert "BASE question one" in text
    assert "SEG1 question two" in text
    assert "SEG2 final question" in text
    assert "ABANDONED" not in text


def test_export_session_on_demand_broken_codex_chain_returns_none(
    chain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A broken paginated Codex chain warns and returns None without writing."""
    monkeypatch.chdir(chain["tmp"])
    base_export = chain["tmp"] / "exported-sessions" / "codex" / (
        chain["base"].stem + ".txt"
    )
    monkeypatch.setattr(
        "claude_code_tools.export_codex_session.default_export_path",
        lambda session_file, agent: base_export,
    )
    chain["seg1"].unlink()

    exported = _export_session_on_demand(chain["base"])

    assert exported is None
    assert not base_export.exists()
    assert SEG1 in capsys.readouterr().out


def test_export_session_on_demand_claude_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude sessions continue to dispatch to export_claude_session."""
    monkeypatch.chdir(tmp_path)
    project_dir = tmp_path / "claude-project"
    project_dir.mkdir()
    session_file = tmp_path / "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa.jsonl"
    _write_jsonl(
        session_file,
        [
            {
                "type": "user",
                "sessionId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "cwd": str(project_dir),
                "message": {"role": "user", "content": "Hello Claude"},
            },
            {
                "type": "assistant",
                "sessionId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "cwd": str(project_dir),
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Hello from Claude"}],
                },
            },
        ],
    )

    exported = _export_session_on_demand(session_file)

    assert exported is not None
    assert exported.exists()
    assert exported.parent == project_dir / "exported-sessions" / "claude"
    text = exported.read_text(encoding="utf-8")
    assert "> Hello Claude" in text
    assert "⏺ Hello from Claude" in text
