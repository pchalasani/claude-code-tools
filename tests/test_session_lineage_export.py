"""On-demand lineage export dispatches Codex rollouts to export_codex_session (#277)."""

import errno
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from claude_code_tools.export_all import export_single_session
from claude_code_tools.export_session import (
    export_with_yaml_frontmatter,
    parse_exported_session,
)
from claude_code_tools.session_lineage import (
    _export_session_on_demand,
    get_continuation_lineage,
)
from tests.test_codex_history_chain import (  # noqa: F401
    SEG1,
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
    assert export_single_session(rollout, "codex")["status"] == "skipped"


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
    metadata, text = parse_exported_session(trimmed_node.exported_file)
    assert metadata["agent"] == "codex"
    assert "> Trimmed Codex question" in text
    assert "⏺ Trimmed Codex answer" in text
    assert continued_node.parent is trimmed_node


def test_export_session_on_demand_paginated_codex_chain(
    chain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On-demand export of a paginated Codex rollout includes every segment."""
    monkeypatch.chdir(chain["tmp"])
    base_export = chain["tmp"] / "proj" / "exported-sessions" / "codex" / (
        chain["base"].stem + ".txt"
    )

    exported = _export_session_on_demand(chain["base"])

    assert exported is not None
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
    base_export = chain["tmp"] / "proj" / "exported-sessions" / "codex" / (
        chain["base"].stem + ".txt"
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
    metadata, text = parse_exported_session(exported)
    assert metadata["agent"] == "claude"
    assert "> Hello Claude" in text
    assert "⏺ Hello from Claude" in text


def test_lineage_returns_indexed_export(tmp_path: Path) -> None:
    """Batch and lineage produce the same parseable file."""
    rollout = tmp_path / ".codex" / "rollout-indexed.jsonl"
    records = _codex_rollout_records("indexed", tmp_path, "Question", "Answer")
    _write_jsonl(rollout, records)
    batch = export_single_session(rollout, "codex")
    assert batch["status"] == "exported", batch["error"]
    indexed_path = batch["export_file"]
    before = parse_exported_session(indexed_path)

    assert _export_session_on_demand(rollout) == indexed_path
    assert parse_exported_session(indexed_path) == before
    assert export_single_session(rollout, "codex")["status"] == "skipped"


@pytest.mark.parametrize("existing", [False, True], ids=["new", "refresh"])
def test_failed_yaml_write_preserves_export(tmp_path: Path, existing: bool) -> None:
    """A UTF-8 encoding failure leaves a new path absent or an old export intact."""
    rollout = tmp_path / ".codex" / "rollout-write-error.jsonl"
    records = _codex_rollout_records("write-error", tmp_path, "Question", "Answer")
    _write_jsonl(rollout, records)
    indexed_path = tmp_path / "exported-sessions" / "codex" / "rollout-write-error.txt"
    if existing:
        assert export_single_session(rollout, "codex")["status"] == "exported"
    previous = indexed_path.read_bytes() if existing else None
    records[-1]["payload"]["content"][0]["text"] = chr(0xD800)
    _write_jsonl(rollout, records)

    failed = export_single_session(rollout, "codex", force=True)
    assert failed["status"] == "failed"
    assert "surrogates not allowed" in failed["error"]
    assert _export_session_on_demand(rollout) is None
    if previous is None:
        assert not indexed_path.exists()
    else:
        assert indexed_path.read_bytes() == previous
    assert set(indexed_path.parent.iterdir()) == ({indexed_path} if existing else set())


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACL syntax")
@pytest.mark.parametrize(
    ("acl", "can_create_subdirectory"),
    [
        ("everyone deny add_subdirectory", False),
        ("everyone deny add_file,directory_inherit,only_inherit", True),
    ],
    ids=["no-subdirectory", "no-file-in-subdirectory"],
)
def test_new_export_with_file_only_creation_permissions(
    tmp_path: Path, acl: str, can_create_subdirectory: bool
) -> None:
    """Export when an ACL allows direct files and blocks nested staging."""
    rollout = tmp_path / "rollout-file-only.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("file-only", tmp_path, "Q", "Reply"))
    output_dir = tmp_path / "exports"
    output_dir.mkdir()
    subprocess.run(["chmod", "+a", acl, output_dir], check=True)

    try:
        (output_dir / "control.txt").touch()
        control_dir = output_dir / "control-dir"
        if can_create_subdirectory:
            control_dir.mkdir()
            with pytest.raises(PermissionError):
                (control_dir / "control.txt").touch()
            control_dir.rmdir()
        else:
            with pytest.raises(PermissionError):
                control_dir.mkdir()
        target = output_dir / "indexed.txt"
        export_with_yaml_frontmatter(rollout, target, "codex")
        assert "⏺ Reply" in parse_exported_session(target)[1]
        assert set(output_dir.iterdir()) == {output_dir / "control.txt", target}
    finally:
        subprocess.run(["chmod", "-a", acl, output_dir], check=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACL syntax")
def test_new_export_inherits_directory_file_acl(tmp_path: Path) -> None:
    """New exports inherit ACL entries that apply to direct files only."""
    rollout = tmp_path / "rollout-inherit.jsonl"
    records = _codex_rollout_records("inherit", tmp_path, "Question", "Reply")
    _write_jsonl(rollout, records)
    output_dir = tmp_path / "exports"
    output_dir.mkdir()
    acl = "everyone deny execute,file_inherit,only_inherit"
    subprocess.run(["chmod", "+a", acl, output_dir], check=True)

    target = output_dir / "indexed.txt"
    export_with_yaml_frontmatter(rollout, target, "codex")
    assert "⏺ Reply" in parse_exported_session(target)[1]
    acl_listing = subprocess.check_output(["ls", "-le", target], text=True)
    assert "group:everyone inherited deny execute" in acl_listing


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACL syntax")
def test_new_export_without_directory_delete_permission(tmp_path: Path) -> None:
    """Publishing a new export does not require removing anything beside it."""
    rollout = tmp_path / "rollout-no-delete.jsonl"
    records = _codex_rollout_records("no-delete", tmp_path, "Question", "Reply")
    _write_jsonl(rollout, records)
    output_dir = tmp_path / "exports"
    output_dir.mkdir()
    acl = "everyone deny delete_child"
    subprocess.run(["chmod", "+a", acl, output_dir], check=True)

    try:
        (output_dir / "control").mkdir()
        with pytest.raises(PermissionError):
            (output_dir / "control").rmdir()
        target = output_dir / "indexed.txt"
        export_with_yaml_frontmatter(rollout, target, "codex")
        assert "⏺ Reply" in parse_exported_session(target)[1]
        assert set(output_dir.iterdir()) == {output_dir / "control", target}
        assert target.stat().st_mode & 0o077 == 0
    finally:
        subprocess.run(["chmod", "-a", acl, output_dir], check=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACL syntax")
def test_refresh_preserves_macos_acl(tmp_path: Path) -> None:
    """An explicit ACL on a transcript survives a batch refresh."""
    rollout = tmp_path / ".codex" / "rollout-acl.jsonl"
    records = _codex_rollout_records("acl", tmp_path, "Question", "Answer")
    _write_jsonl(rollout, records)
    initial = export_single_session(rollout, "codex")
    assert initial["status"] == "exported"
    target = initial["export_file"]
    subprocess.run(["chmod", "+a", "everyone deny execute", target], check=True)
    assert export_single_session(rollout, "codex", force=True)["status"] == "exported"
    acl = subprocess.check_output(["ls", "-le", target], text=True)
    assert "group:everyone deny execute" in acl


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires a POSIX FIFO")
def test_yaml_export_to_fifo_keeps_stream(tmp_path: Path) -> None:
    """A FIFO receives the completed export and remains usable as a FIFO."""
    rollout = tmp_path / "rollout-fifo.jsonl"
    records = _codex_rollout_records("fifo", tmp_path, "Question", "Answer")
    _write_jsonl(rollout, records)
    fifo = tmp_path / "stream"
    os.mkfifo(fifo)
    descriptor = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as reader:
        export_with_yaml_frontmatter(rollout, fifo, "codex")
        assert fifo.is_fifo()
        assert b"> Question" in reader.read()


def test_refresh_replaces_write_only_hardlink(tmp_path: Path) -> None:
    """A refresh replaces only the indexed name and preserves its mode."""
    rollout = tmp_path / ".codex" / "rollout-links.jsonl"
    records = _codex_rollout_records("links", tmp_path, "Question", "Answer")
    _write_jsonl(rollout, records)
    batch = export_single_session(rollout, "codex")
    assert batch["status"] == "exported"
    indexed = batch["export_file"]
    alias = tmp_path / "linked.txt"
    alias.hardlink_to(indexed)
    indexed.chmod(0o200)
    records[-1]["payload"]["content"][0]["text"] = "Updated reply"
    _write_jsonl(rollout, records)
    try:
        assert _export_session_on_demand(rollout) == indexed
        assert not indexed.samefile(alias)
        assert indexed.stat().st_mode & 0o777 == 0o200
    finally:
        indexed.chmod(0o600)
        alias.chmod(0o600)
    assert "Updated reply" in parse_exported_session(indexed)[1]
    assert "⏺ Answer" in parse_exported_session(alias)[1]


@pytest.mark.parametrize("case", ["refresh", "race", "symlink", "no-delete"])
def test_interrupted_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A failed writer cannot damage the old export or a concurrent success."""
    rollout = tmp_path / "rollout-error.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("error", tmp_path, "Q", "New"))
    target = tmp_path / "indexed.txt"
    old = tmp_path / "original" if case == "symlink" else target
    old.write_bytes(b"previous")
    before = old.stat()
    if case == "symlink":
        target.symlink_to(old)

    def interrupt(*args: object, **kwargs: object) -> None:
        if case == "race":
            monkeypatch.undo()
            export_with_yaml_frontmatter(rollout, target, "codex")
        raise OSError(errno.ENOSPC, "disk full")

    # Interrupt publication in both the old copy and the atomic rename path.
    monkeypatch.setattr(shutil, "copyfileobj", interrupt)
    monkeypatch.setattr(os, "replace", interrupt)
    acl = "everyone deny delete_child"
    if case == "no-delete":
        if sys.platform != "darwin":
            pytest.skip("macOS ACL syntax")
        subprocess.run(["chmod", "+a", acl, tmp_path], check=True)
    try:
        with pytest.raises(OSError):
            export_with_yaml_frontmatter(rollout, target, "codex")
    finally:
        if case == "no-delete":
            subprocess.run(["chmod", "-a", acl, tmp_path], check=True)
    if case == "race":
        assert "⏺ New" in parse_exported_session(target)[1]
    else:
        assert target.read_bytes() == b"previous"
        assert old.stat().st_mtime_ns == before.st_mtime_ns
        assert target.is_symlink() == (case == "symlink")
    assert set(tmp_path.iterdir()) == {rollout, old, target}


def test_single_write_for_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publishing needs no second transcript-sized copy."""
    rollout = tmp_path / "rollout-space.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("space", tmp_path, "Q", "New"))
    target = tmp_path / "indexed.txt"
    target.write_text("old")

    def no_space(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "no room for another copy")

    monkeypatch.setattr(shutil, "copyfileobj", no_space)
    export_with_yaml_frontmatter(rollout, target, "codex")
    assert "⏺ New" in parse_exported_session(target)[1]


def test_refresh_keeps_transcript_private(tmp_path: Path) -> None:
    """Do not interpret an old ACL mask as permission for the entire group."""
    rollout = tmp_path / "rollout-private.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("private", tmp_path, "Q", "New"))
    target = tmp_path / "indexed.txt"
    target.write_text("old")
    target.chmod(0o640)
    export_with_yaml_frontmatter(rollout, target, "codex")
    assert target.stat().st_mode & 0o777 == 0o600
    assert "⏺ New" in parse_exported_session(target)[1]


def test_unusable_custom_root_project_is_session_failure(tmp_path: Path) -> None:
    """One inaccessible project must not abort the batch."""
    rollout = tmp_path / "custom" / "rollout-unusable.jsonl"
    project = tmp_path / "not-a-directory"
    project.touch()
    _write_jsonl(rollout, _codex_rollout_records("bad", project, "Q", "A"))
    result = export_single_session(rollout, "codex")
    assert result["status"] == "failed"
    assert str(project) in result["error"]


def test_dangling_link_does_not_overwrite_unrelated_file(tmp_path: Path) -> None:
    """A missing component before .. cannot be collapsed through a symlink."""
    rollout = tmp_path / "rollout-dangling.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("link", tmp_path, "Q", "A"))
    unrelated = tmp_path / "keep.txt"
    unrelated.write_bytes(b"keep")
    target = tmp_path / "link.txt"
    target.symlink_to("missing/../keep.txt")
    with pytest.raises(FileNotFoundError):
        export_with_yaml_frontmatter(rollout, target, "codex")
    assert unrelated.read_bytes() == b"keep"
    assert target.is_symlink()


def test_create_through_symlink(tmp_path: Path) -> None:
    """Follow relative symlinks even if the final file has not been created."""
    rollout = tmp_path / "rollout-symlink.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("link", tmp_path, "Q", "A"))
    link = tmp_path / "link.txt"
    link.symlink_to("new.txt")
    export_with_yaml_frontmatter(rollout, link, "codex")
    assert link.is_symlink()
    assert "⏺ A" in parse_exported_session(tmp_path / "new.txt")[1]


def test_stage_in_physical_directory(tmp_path: Path) -> None:
    """A symlink before .. changes the parent used for staging."""
    rollout = tmp_path / "rollout-dir.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("dir", tmp_path, "Q", "A"))
    (tmp_path / "real" / "child").mkdir(parents=True)
    (tmp_path / "link").symlink_to("real/child")
    target = tmp_path / "link" / ".." / "exports" / "new.txt"
    export_with_yaml_frontmatter(rollout, target, "codex")
    assert "⏺ A" in parse_exported_session(target)[1]


@pytest.mark.parametrize("suffix", ["/", "/."])
def test_directory_only_link_target(tmp_path: Path, suffix: str) -> None:
    """Directory-only symlink syntax cannot name a regular transcript."""
    rollout = tmp_path / "rollout-link.jsonl"
    _write_jsonl(rollout, _codex_rollout_records("dir", tmp_path, "Q", "A"))
    unrelated = tmp_path / "keep.txt"
    unrelated.write_bytes(b"keep")
    target = tmp_path / "link.txt"
    os.symlink("keep.txt" + suffix, target)
    with pytest.raises(NotADirectoryError):
        export_with_yaml_frontmatter(rollout, target, "codex")
    assert unrelated.read_bytes() == b"keep"
