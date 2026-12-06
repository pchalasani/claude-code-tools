"""New Codex copies must rebind both metadata identity keys when present (#275)."""

import json
import shutil
from pathlib import Path

import pytest

from claude_code_tools.trim_session import (
    trim_and_create_session,
    update_session_id_in_file,
)


@pytest.mark.parametrize(
    "identity_keys", [("id", "session_id"), ("id",), ("session_id",)]
)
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


@pytest.mark.parametrize("ancestor_first", [False, True])
@pytest.mark.parametrize(
    "operation", ["clone", "trim", "trim-bare", "trim-alias", "smart-trim"]
)
def test_fork_copy_preserves_ancestor(
    tmp_path: Path, ancestor_first: bool, operation: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep replayed parent metadata intact in either native header order."""
    from claude_code_tools.export_session import (
        extract_session_metadata as export_meta,
    )
    from claude_code_tools.find_codex_session import (
        clone_session, extract_session_metadata,
    )
    from claude_code_tools.session_utils import get_session_uuid

    child = "abcd1111-1111-4111-8111-111111111111"
    parent = "abcd2222-2222-4222-8222-222222222222"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    prefix = "" if operation == "trim-bare" else "rollout-2026-11-30T01-02-03-"
    source = sessions / f"{prefix}{child.upper()}.jsonl"
    owners = [parent, child] if ancestor_first else [child, parent]
    headers = [
        {"type": "session_meta", "payload": {"id": sid.upper(), "session_id": sid}}
        for sid in owners
    ]
    message = {
        "type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "x" * 8000}],
        },
    }
    source.write_text("".join(json.dumps(row) + "\n" for row in [*headers, message]))
    original = source.read_bytes()
    if operation == "trim-alias":
        alias = tmp_path / "review.jsonl"
        alias.symlink_to(source)
        source = alias
    if operation == "clone":
        clone_session(str(source), child, str(tmp_path), shell_mode=True)
        output, = set(sessions.glob("*.jsonl")) - {source}
    elif operation == "smart-trim":
        import sys
        from claude_code_tools import smart_trim
        from claude_code_tools.trim_session import is_trimmed_session

        monkeypatch.setattr(
            sys, "argv", ["smart-trim", str(source), "--output-dir", str(sessions)]
        )
        monkeypatch.setattr(
            smart_trim, "identify_trimmable_lines_cli",
            lambda *args, **kwargs: [(2, "long output", "text")],
        )
        smart_trim.main()
        output, = set(sessions.rglob("*.jsonl")) - {source}
        assert is_trimmed_session(output)
    else:
        result = trim_and_create_session(
            "codex", source, None, 1000, output_dir=sessions,
            trim_assistant_messages=1,
        )
        output = Path(result["output_file"])
    copied = [json.loads(row)["payload"] for row in output.read_text().splitlines()[:2]]
    new_id = get_session_uuid(output.name)
    assert new_id != child
    meta = extract_session_metadata(output)
    assert meta and meta["id"] == new_id
    assert export_meta(output, "codex")["session_id"] == new_id
    bare_alias = tmp_path / f"{new_id}.jsonl"
    shutil.copyfile(output, bare_alias)
    bare_export_id = export_meta(bare_alias, "codex")["session_id"]
    misleading_name = f"rollout-2026-11-30T02-00-00-{parent}.jsonl"
    misleading_alias = tmp_path / misleading_name
    misleading_alias.symlink_to(output)
    alias_meta = extract_session_metadata(misleading_alias)
    assert alias_meta
    assert (alias_meta["id"], bare_export_id) == (new_id, new_id)
    from claude_code_tools.session_resolution import resolve_session_query

    resolved = resolve_session_query(
        new_id, agent="codex", codex_home=str(tmp_path),
        claude_home=str(tmp_path / "claude"),
    )
    assert resolved.session_file == output
    assert copied[0] == {"id": new_id, "session_id": new_id}
    assert copied[1] == headers[owners.index(parent)]["payload"]
    assert source.read_bytes() == original


def test_clone_preserves_utf8_search_and_single_key_identity(tmp_path: Path) -> None:
    """The finder reopens a clone by its new ID and finds retained Unicode text."""
    from claude_code_tools.find_codex_session import (
        clone_session,
        extract_session_metadata,
        search_keywords_in_file,
    )
    from claude_code_tools.session_utils import get_session_uuid

    sid = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{sid}.jsonl"
    header = {"type": "session_meta", "payload": {
        "session_id": sid, "git": {"branch": "série"},
    }}
    message = {
        "type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "café saved"}],
        },
    }
    text = json.dumps(message, ensure_ascii=False)
    source.write_text(json.dumps(header, ensure_ascii=False) + "\n" + text)
    clone_session(str(source), sid, str(tmp_path), shell_mode=True)
    output, = set(tmp_path.glob("*.jsonl")) - {source}
    assert output.read_bytes().endswith(b"\n")
    assert search_keywords_in_file(output, ["café"])[0]
    assert search_keywords_in_file(output, ["série"])[0]
    meta = extract_session_metadata(output)
    assert meta and meta["id"] == get_session_uuid(output.name)


def test_clone_legacy_rollout_reopens(tmp_path: Path) -> None:
    """The native legacy header and the clone's filename name the same session."""
    from claude_code_tools.find_codex_session import clone_session
    from claude_code_tools.resolve_session import _is_legacy_codex_rollout

    sid = "11111111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{sid}.jsonl"
    header = {"id": sid, "timestamp": "2026-11-30T01:02:03Z", "git": {}}
    source.write_text(json.dumps(header) + "\n")
    assert _is_legacy_codex_rollout(source)
    clone_session(str(source), sid, str(tmp_path), shell_mode=True)
    output, = set(tmp_path.glob("*.jsonl")) - {source}
    assert _is_legacy_codex_rollout(output)


@pytest.mark.parametrize("shape", ["legacy", "id", "session_id"])
def test_finder_uses_old_clone_filename(tmp_path: Path, shape: str) -> None:
    """An old copy retaining its parent's ID still resumes its own UUID."""
    from claude_code_tools.find_codex_session import (
        extract_session_id_from_filename,
        extract_session_metadata,
    )

    child = "11111111-1111-4111-8111-111111111111"
    old_id = "22222222-2222-4222-8222-222222222222"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    header = (
        {"id": old_id, "timestamp": "2026-11-30T01:02:03Z", "git": {}}
        if shape == "legacy"
        else {"type": "session_meta", "payload": {shape: old_id, "cwd": str(tmp_path)}}
    )
    path.write_text(json.dumps(header) + "\n")
    meta = extract_session_metadata(path)
    selected = meta["id"] if meta else extract_session_id_from_filename(path.name)
    assert selected == child
    alias = sessions / f"rollout-2026-11-30T01-02-03-{old_id}.jsonl"
    if shape != "legacy":
        alias.symlink_to(path)
        alias_meta = extract_session_metadata(alias)
        assert alias_meta and alias_meta["id"] == child
    if shape == "session_id":
        from claude_code_tools.export_session import (
            extract_session_metadata as export_meta,
        )
        from claude_code_tools.session_resolution import resolve_session_query

        assert export_meta(path, "codex")["session_id"] == path.stem
        assert export_meta(alias, "codex")["session_id"] == path.stem

        resolved = resolve_session_query(
            child, agent="codex", codex_home=str(tmp_path),
            claude_home=str(tmp_path / "claude"),
        )
        assert resolved.session_file == path


@pytest.mark.parametrize("owner_first", [False, True])
def test_resolve_fork_with_one_alternate_id(
    tmp_path: Path, owner_first: bool
) -> None:
    """Accept the alternate ID only when it names the requested file."""
    from claude_code_tools.session_resolution import resolve_session_query

    parent = "aaaa1111-1111-4111-8111-111111111111"
    child = "bbbb2222-2222-4222-8222-222222222222"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    first, second = (child, parent) if owner_first else (parent, child)
    records = [
        {"type": "session_meta", "payload": {"session_id": first}},
        {"type": "session_meta", "payload": {"id": second, "cwd": str(tmp_path)}},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    resolved = resolve_session_query(
        child, agent="codex", codex_home=str(tmp_path),
        claude_home=str(tmp_path / "claude"),
    )
    assert resolved.session_file == path


def test_renamed_rollout_retains_header_identity(tmp_path: Path) -> None:
    """A backup prefix and an unmatched bare filename cannot supply an owner."""
    from claude_code_tools.export_session import (
        extract_session_metadata as export_meta,
    )
    from claude_code_tools.find_codex_session import extract_session_metadata

    owner = "aaaa1111-1111-4111-8111-111111111111"
    other = "bbbb2222-2222-4222-8222-222222222222"
    header = json.dumps({"type": "session_meta", "payload": {"id": owner}}) + "\n"
    backup = tmp_path / f"rollout-backup-{other}.jsonl"
    bare = tmp_path / f"{other}.jsonl"
    backup.write_text(header)
    bare.write_text(header)
    meta = extract_session_metadata(backup)
    assert meta
    link = tmp_path / f"rollout-2026-11-30T02-00-00-{owner}.jsonl"
    link.symlink_to(bare)
    alias_meta = extract_session_metadata(link)
    bare_meta = extract_session_metadata(bare)
    assert alias_meta and bare_meta
    ids = meta["id"], export_meta(bare, "codex")["session_id"]
    assert (alias_meta["id"], bare_meta["id"], *ids) == (owner,) * 4


def test_clone_legacy_rollout_with_optional_fields(tmp_path: Path) -> None:
    """A copied legacy header retains its shape when optional metadata is null."""
    from claude_code_tools.find_codex_session import clone_session
    from claude_code_tools.session_utils import get_session_uuid

    owner = "aaaa1111-1111-4111-8111-111111111111"
    path = tmp_path / f"rollout-2025-08-27T19-44-13-{owner}.jsonl"
    header = {
        "id": owner, "timestamp": "2025-08-27T19:44:13Z",
        "instructions": None, "git": None,
    }
    records = [
        header, {"record_type": "state"},
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "saved question"}
        ]},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    clone_session(str(path), owner, str(tmp_path), shell_mode=True)
    output, = set(tmp_path.glob("*.jsonl")) - {path}
    actual = [json.loads(row) for row in output.read_text().splitlines()]
    assert actual == [{**header, "id": get_session_uuid(output.name)}, *records[1:]]


@pytest.mark.parametrize("branch", ["", "main"])
def test_export_alias_prioritizes_owning_target(tmp_path: Path, branch: str) -> None:
    """A symlink named for a replayed parent still exports the target's UUID."""
    from claude_code_tools.export_session import extract_session_metadata

    ancestor = "aaaa1111-1111-4111-8111-111111111111"
    owner = "bbbb2222-2222-4222-8222-222222222222"
    target = tmp_path / f"rollout-2026-11-30T02-00-00-{owner}.jsonl"
    alias = tmp_path / f"rollout-2026-11-30T01-00-00-{ancestor}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {
            "id": sid, "cwd": str(tmp_path), "git": {"branch": branch},
        }}
        for sid in (ancestor, owner)
    ]
    target.write_text("".join(json.dumps(row) + "\n" for row in rows))
    alias.symlink_to(target)
    assert extract_session_metadata(alias, "codex")["session_id"] == owner


@pytest.mark.parametrize("field", ["cwd", "renamed_id", "bare_id"])
def test_branchless_fork_clone_exports_owner(tmp_path: Path, field: str) -> None:
    """A fork clone retains its own project and identity after a rename."""
    from claude_code_tools.export_session import extract_session_metadata
    from claude_code_tools.find_codex_session import clone_session
    from claude_code_tools.session_utils import get_session_uuid

    ancestor = "aaaa1111-1111-4111-8111-111111111111"
    owner = "bbbb2222-2222-4222-8222-222222222222"
    source = tmp_path / f"rollout-2026-11-30T02-00-00-{owner}.jsonl"
    records = [
        {"type": "session_meta", "payload": {"id": sid, "cwd": cwd}}
        for sid, cwd in ((ancestor, "/parent"), (owner, "/child"))
    ]
    source.write_text("".join(json.dumps(record) + "\n" for record in records))
    clone_session(str(source), owner, str(tmp_path), shell_mode=True)
    output, = set(tmp_path.glob("*.jsonl")) - {source}
    clone_id = get_session_uuid(output.name)
    if field == "cwd":
        assert extract_session_metadata(output, "codex")["cwd"] == "/child"
    else:
        name = "review" if field == "renamed_id" else owner
        output = output.rename(tmp_path / f"{name}.jsonl")
        assert extract_session_metadata(output, "codex")["session_id"] == clone_id


@pytest.mark.parametrize("legacy_parent", [False, True])
def test_export_trimmed_fork_retains_immediate_lineage(
    tmp_path: Path, legacy_parent: bool
) -> None:
    """Replayed ancestor lineage must stay on the ancestor header."""
    from claude_code_tools.export_session import extract_session_metadata

    owner = "aaaa1111-1111-4111-8111-111111111111"
    ancestor = "bbbb2222-2222-4222-8222-222222222222"
    source = tmp_path / f"rollout-2026-11-30T01-00-00-{owner}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": ancestor},
         "trim_metadata": {"parent_file": "/synthetic/grandparent.jsonl"}},
        {"type": "session_meta", "payload": {"id": owner}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "x" * 8000}],
        }},
    ]
    if legacy_parent:
        rows[0] = {
            "id": ancestor, "timestamp": "2025-08-27T19:44:13Z",
            "trim_metadata": {"parent_file": "/synthetic/grandparent.jsonl"},
        }
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = trim_and_create_session(
        "codex", source, None, 1000, output_dir=tmp_path / "copies",
        trim_assistant_messages=1,
    )
    meta = extract_session_metadata(Path(result["output_file"]), "codex")
    assert Path(meta["parent_session_file"]).resolve() == source.resolve()


def test_renamed_copy_refuses_unrelated_malformed_header(tmp_path: Path) -> None:
    """Without corroborating evidence, a malformed UUID can belong to the owner."""
    source = tmp_path / "review.jsonl"
    owner = "aaaa1111-1111-4111-8111-111111111111"
    clone = "bbbb2222-2222-4222-8222-222222222222"
    rows = [
        {"type": "session_meta", "payload": {"id": sid, "cwd": cwd}}
        for sid, cwd in (("invalid", "/broken"), (owner, "/child"))
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    copy = tmp_path / f"{clone}.jsonl"
    shutil.copyfile(source, copy)
    with pytest.raises(ValueError, match="no unique owning header"):
        update_session_id_in_file(copy, clone, "codex", source)
    assert source.read_bytes() == copy.read_bytes()


@pytest.mark.parametrize("descriptive", [False, True])
def test_valid_alias_recovers_malformed_primary_id(
    tmp_path: Path, descriptive: bool
) -> None:
    """Retain the real owner if only the primary spelling of its UUID is bad."""
    from claude_code_tools.export_session import extract_session_metadata as export
    from claude_code_tools.find_codex_session import extract_session_metadata as find

    owner = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    clone = "cccc3333-3333-4333-8333-333333333333"
    name = "review" if descriptive else f"rollout-2026-11-30T01-00-00-{owner}"
    source = tmp_path / f"{name}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {
            "id": "invalid", "session_id": owner,
            "cwd": "/child", "forked_from_id": parent,
        }},
        {"type": "session_meta", "payload": {"id": parent, "cwd": "/parent"}},
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    copy = tmp_path / f"{clone}.jsonl"
    shutil.copyfile(source, copy)
    update_session_id_in_file(copy, clone, "codex", source)
    records = [json.loads(line) for line in copy.read_text().splitlines()]
    assert records[0]["payload"] == {
        **rows[0]["payload"], "id": clone, "session_id": clone,
    }
    assert records[1] == rows[1]
    found = find(source)
    assert found and found["id"] == export(source, "codex")["session_id"] == owner


def test_finder_prefers_primary_over_filename_matching_alternate(tmp_path: Path) -> None:
    """A conflicting alternate spelling is not evidence of a historical copy."""
    from claude_code_tools.find_codex_session import extract_session_metadata

    owner = "aaaa1111-1111-4111-8111-111111111111"
    other = "bbbb2222-2222-4222-8222-222222222222"
    file = tmp_path / f"rollout-2026-11-30T01-00-00-{other}.jsonl"
    file.write_text(json.dumps({
        "type": "session_meta", "payload": {"id": owner, "session_id": other},
    }) + "\n")
    meta = extract_session_metadata(file)
    assert meta and meta["id"] == owner


@pytest.mark.parametrize("primary", [None, " "])
@pytest.mark.parametrize("stem", ["review", "bbbb2222-2222-4222-8222-222222222222"])
def test_export_blank_primary_uses_uuid_in_renamed_file(
    tmp_path: Path, primary: str | None, stem: str
) -> None:
    """Renaming a rollout preserves its alternate UUID in finder and export."""
    from claude_code_tools.export_session import extract_session_metadata as export
    from claude_code_tools.find_codex_session import extract_session_metadata as find

    owner = "aaaa1111-1111-4111-8111-111111111111"
    file = tmp_path / f"{stem}.jsonl"
    file.write_text(json.dumps({
        "type": "session_meta", "payload": {"id": primary, "session_id": owner},
    }) + "\n")
    found = find(file)
    assert found and found["id"] == export(file, "codex")["session_id"] == owner


def test_export_reverted_leaf_uses_stable_thread_id(tmp_path: Path) -> None:
    """A paginated leaf can store its only thread UUID under session_id."""
    from claude_code_tools.export_session import extract_session_metadata

    thread = "aaaa1111-1111-4111-8111-111111111111"
    leaf = "bbbb2222-2222-4222-8222-222222222222"
    path = tmp_path / f"rollout-2026-11-30T01-00-00-{leaf}.jsonl"
    path.write_text(json.dumps({
        "type": "session_meta",
        "payload": {"history_mode": "paginated", "session_id": thread},
    }) + "\n")
    assert extract_session_metadata(path, "codex")["session_id"] == thread


def test_export_ignores_malformed_header_after_owner(tmp_path: Path) -> None:
    """A damaged replay record cannot replace the owning header or its lineage."""
    from claude_code_tools.export_session import extract_session_metadata

    owner = "aaaa1111-1111-4111-8111-111111111111"
    path = tmp_path / f"rollout-2026-11-30T01-00-00-{owner}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": owner, "cwd": "/child"}},
        {"type": "session_meta", "payload": None, "trim_metadata": {}},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    metadata = extract_session_metadata(path, "codex")
    assert metadata["session_id"] == owner
    assert metadata["derivation_type"] is None


def test_copy_of_renamed_fork_ignores_parent_named_link(tmp_path: Path) -> None:
    """Opening the same renamed copy through a link preserves the same owner."""
    from claude_code_tools.export_session import extract_session_metadata as export

    owner = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    clone = "cccc3333-3333-4333-8333-333333333333"
    path = tmp_path / "review.jsonl"
    alias = tmp_path / f"rollout-2026-11-30T01-00-00-{parent}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"session_id": sid, "cwd": cwd}}
        for sid, cwd in [(owner, "/child"), (parent, "/parent")]
    ]
    rows[0]["payload"]["forked_from_id"] = parent
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    alias.symlink_to(path)
    result = tmp_path / f"{clone}.jsonl"
    shutil.copyfile(alias, result)
    update_session_id_in_file(result, clone, "codex", alias)
    rewritten = [json.loads(line) for line in result.read_text().splitlines()]
    assert rewritten[0]["payload"] == {**rows[0]["payload"], "session_id": clone}
    assert rewritten[1] == rows[1]
    assert export(alias, "codex")["session_id"] == owner


def test_renamed_single_key_copy_exports_stored_id(tmp_path: Path) -> None:
    from claude_code_tools.export_session import extract_session_metadata as export

    owner = "aaaa1111-1111-4111-8111-111111111111"
    path = tmp_path / "review.jsonl"
    path.write_text(json.dumps({
        "type": "session_meta", "payload": {"session_id": owner},
    }) + "\n")
    assert export(path, "codex")["session_id"] == owner


@pytest.mark.parametrize("parent_key", ["forked_from_id", "parent_thread_id", "spawn"])
@pytest.mark.parametrize("child_has_id", [True, False])
@pytest.mark.parametrize("parent_named", [True, False])
def test_trim_renamed_fork_with_recorded_parent(
    tmp_path: Path, child_has_id: bool, parent_named: bool, parent_key: str
) -> None:
    """Explicit parent IDs identify the owning leaf after a rollout is renamed."""
    grandparent = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    child = "cccc3333-3333-4333-8333-333333333333"
    source = tmp_path / (f"{parent}.jsonl" if parent_named else "review.jsonl")
    lineage = (
        {"source": {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}}
        if parent_key == "spawn" else {parent_key: parent}
    )
    headers = [
        {"type": "session_meta", "payload": fields}
        for fields in [
            {"id": grandparent},
            {"id": parent, "forked_from_id": grandparent},
            {"id": child, **lineage},
        ]
    ]
    if not child_has_id:
        del headers[-1]["payload"]["id"]
    turn = {"type": "response_item", "payload": {
        "type": "message", "role": "assistant",
        "content": [{"type": "output_text", "text": "x" * 8000}],
    }}
    source.write_text("".join(json.dumps(row) + "\n" for row in [*headers, turn]))
    result = trim_and_create_session(
        "codex", source, None, 1000, output_dir=tmp_path / "copies",
        trim_assistant_messages=1,
    )
    copied = Path(result["output_file"]).read_text().splitlines()
    records = [json.loads(row) for row in copied[:3]]
    assert records[0]["payload"] == {
        "id": result["session_id"], **lineage,
    }
    assert records[1:] == headers[:2]


@pytest.mark.parametrize("operation", ["trim", "clone"])
@pytest.mark.parametrize("parent_first", [True, False])
@pytest.mark.parametrize("shape", ["idless", "invalid_id", "null_payload"])
def test_ambiguous_codex_copy_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
    operation: str, parent_first: bool, shape: str,
) -> None:
    """An unrelated ID and an unnamed header cannot identify the copy's owner."""
    from claude_code_tools.find_codex_session import clone_session

    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    child_fields = {"cwd": str(tmp_path)}
    if shape == "invalid_id":
        child_fields["id"] = "broken"
    fields = [{"id": parent}, None if shape == "null_payload" else child_fields]
    records = [{"type": "session_meta", "payload": payload} for payload in fields]
    if not parent_first:
        records.reverse()
    contents = "".join(json.dumps(record) + "\n" for record in records)
    source.write_text(contents)

    if operation == "trim":
        with pytest.raises(ValueError, match="Cannot identify the owning Codex"):
            trim_and_create_session("codex", source, None, 1000, output_dir=tmp_path)
    else:
        clone_session(str(source), child, str(tmp_path), shell_mode=True)
        messages = capsys.readouterr()
        assert "Cannot identify the owning Codex" in messages.out + messages.err
        assert "codex resume" not in messages.out
    assert list(tmp_path.rglob("*.jsonl")) == [source]
    assert source.read_text() == contents


@pytest.mark.parametrize("cycle", [False, True])
def test_renamed_fork_needs_identifiable_leaf(tmp_path: Path, cycle: bool) -> None:
    """An unlinked pair and a cycle both leave the owning header ambiguous."""
    ids = [
        "aaaa1111-1111-4111-8111-111111111111",
        "bbbb2222-2222-4222-8222-222222222222",
    ]
    rows = []
    for index, identity in enumerate(ids):
        fields = {"id": identity}
        if cycle:
            fields["forked_from_id"] = ids[1 - index]
        rows.append({"type": "session_meta", "payload": fields})
    source = tmp_path / "review.jsonl"
    source.write_text("".join(json.dumps(record) + "\n" for record in rows))

    with pytest.raises(ValueError, match="Cannot identify the owning Codex"):
        trim_and_create_session("codex", source, None, 1000, output_dir=tmp_path)
    assert list(tmp_path.rglob("*.jsonl")) == [source]


@pytest.mark.parametrize("parent_first", [True, False])
def test_canonical_parent_named_copy_rebinds_child(
    tmp_path: Path, parent_first: bool
) -> None:
    """Lineage identifies a child even when a backup uses its parent's filename."""
    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    copy_id = "cccc3333-3333-4333-8333-333333333333"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{parent}.jsonl"
    ancestor = {"type": "session_meta", "payload": {"id": parent}}
    child_meta = {
        "type": "session_meta", "payload": {"id": child, "forked_from_id": parent}
    }
    rows = [ancestor, child_meta] if parent_first else [child_meta, ancestor]
    source.write_text("".join(json.dumps(record) + "\n" for record in rows))
    output = tmp_path / f"{copy_id}.jsonl"
    shutil.copyfile(source, output)
    update_session_id_in_file(output, copy_id, "codex", source)
    actual = [json.loads(line) for line in output.read_text().splitlines()]
    assert actual == [
        {"type": "session_meta", "payload": {"id": copy_id, "forked_from_id": parent}},
        ancestor,
    ]


@pytest.mark.parametrize("key", ["id", "session_id"])
def test_canonical_parent_named_backup_reads_child(tmp_path: Path, key: str) -> None:
    """Finder and export use child metadata from a parent-named backup."""
    from claude_code_tools.export_session import extract_session_metadata as export
    from claude_code_tools.find_codex_session import extract_session_metadata as find

    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{parent}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": parent, "cwd": "/parent"}},
        {"type": "session_meta", "payload": {
            key: child, "forked_from_id": parent, "cwd": "/child",
        }},
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    found = find(source)
    assert found and (found["id"], found["cwd"]) == (child, "/child")
    exported = export(source, "codex")
    assert (exported["session_id"], exported["cwd"]) == (child, "/child")


@pytest.mark.parametrize("matches_filename", [True, False])
def test_truncated_record_requires_filename_confirmed_owner(
    tmp_path: Path, matches_filename: bool
) -> None:
    """A surviving unlinked header could be an ancestor of a damaged record."""
    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    clone = "cccc3333-3333-4333-8333-333333333333"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    first_id = child if matches_filename else parent
    first = {"type": "session_meta", "payload": {"id": first_id}}
    truncated = json.dumps({"type": "session_meta", "payload": {"id": child}})[:-1]
    content = json.dumps(first) + "\n" + truncated + "\n"
    source.write_text(content)
    output = tmp_path / f"{clone}.jsonl"
    shutil.copyfile(source, output)
    if matches_filename:
        update_session_id_in_file(output, clone, "codex", source)
        header, tail = output.read_text().splitlines()
        assert json.loads(header)["payload"]["id"] == clone
        assert tail == truncated
    else:
        with pytest.raises(ValueError, match="no unique owning header"):
            update_session_id_in_file(output, clone, "codex", source)
        assert output.read_text() == content
    assert source.read_text() == content


@pytest.mark.parametrize("optional_fields", [False, True])
@pytest.mark.parametrize("duplicate", [False, True])
def test_clone_refuses_hollow_legacy_header(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
    optional_fields: bool, duplicate: bool,
) -> None:
    """An ID and a timestamp alone cannot support a resumable legacy copy."""
    from claude_code_tools.find_codex_session import clone_session

    owner = "aaaa1111-1111-4111-8111-111111111111"
    source = tmp_path / f"rollout-2025-08-27T19-44-13-{owner}.jsonl"
    header = {"id": owner, "timestamp": "2025-08-27T19:44:13Z"}
    optional = {"git": None, "instructions": None} if optional_fields else {}
    content = json.dumps({**header, **optional}) + "\n"
    if duplicate:
        other = {**header, "id": "bbbb2222-2222-4222-8222-222222222222"}
        content += json.dumps(other) + "\n"
    source.write_text(content)
    clone_session(str(source), owner, str(tmp_path), shell_mode=True)
    captured = capsys.readouterr()
    assert "legacy" in (captured.out + captured.err).lower()
    assert "codex resume" not in captured.out
    assert list(tmp_path.glob("*.jsonl")) == [source]
    assert source.read_text() == content


def test_damaged_legacy_header_prevents_copy_of_ancestor(tmp_path: Path) -> None:
    """A malformed legacy header can own the transcript despite another valid ID."""
    child = "aaaa1111-1111-4111-8111-111111111111"
    parent = "bbbb2222-2222-4222-8222-222222222222"
    copy_id = "cccc3333-3333-4333-8333-333333333333"
    source = tmp_path / f"rollout-2026-11-30T01-02-03-{child}.jsonl"
    rows = [
        {"id": child, "timestamp": None, "git": {}},
        {"id": parent, "timestamp": "2026-11-30T01:02:03Z", "git": {}},
    ]
    content = "".join(json.dumps(record) + "\n" for record in rows)
    source.write_text(content)
    output = tmp_path / f"{copy_id}.jsonl"
    shutil.copyfile(source, output)
    with pytest.raises(ValueError, match="no unique owning header"):
        update_session_id_in_file(output, copy_id, "codex", source)
    assert output.read_text() == source.read_text() == content
