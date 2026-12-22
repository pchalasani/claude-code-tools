"""Tests for Codex paginated-history chains (issue #274).

A synthetic chain is written to a real tmp Codex home: a base file
plus two segments, where the base holds an abandoned turn past the
byte offset its child inherits. No mocks.
"""

import json
import sqlite3
from pathlib import Path
from typing import NamedTuple

import pytest

from claude_code_tools.codex_history_chain import (
    CodexHistory,
    CodexHistoryChainError,
    codex_thread_files,
    codex_thread_id_from_filename,
    is_codex_segment_file,
    is_codex_single_file,
    iter_codex_history_lines,
    parse_codex_rollout_name,
    resolve_codex_history,
    write_flat_codex_history,
)
from claude_code_tools.codex_continue import expand_codex_history_files
from claude_code_tools.find_codex_session import handle_export_session
from claude_code_tools.port_codex_to_claude import (
    port_codex_session_to_claude,
)
from claude_code_tools.port_service import PortSessionError, port_codex_session
from claude_code_tools.session_utils import count_user_messages, get_session_uuid

SESSION = "01a1b616-7dae-7053-83ca-6e91f2acb866"
SEG1 = "01a1dbff-409b-7c63-b407-e275e0da8145"
SEG2 = "01a1e6fc-9a41-7b50-b1c0-bd9d85360256"
FORK = "01a1f000-0000-7000-8000-000000000001"


def _line(record: dict) -> bytes:
    """Encode one JSONL record."""
    return (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")


def _meta(cwd: str, base: tuple[str, int] | None, sid: str = SESSION) -> bytes:
    """Build a paginated session_meta line."""
    payload: dict = {
        "id": sid,
        "session_id": sid,
        "timestamp": "2026-11-07T07:58:09.000Z",
        "cwd": cwd,
        "git": {"branch": "main"},
        "history_mode": "paginated",
    }
    if base is not None:
        payload["history_base"] = {
            "thread_id": base[0],
            "end_ordinal_exclusive": 0,
            "end_byte_offset": base[1],
        }
    return _line(
        {"timestamp": payload["timestamp"], "type": "session_meta",
         "payload": payload}
    )


def _msg(role: str, text: str, ts: str = "2026-11-07T08:00:00.000Z") -> bytes:
    """Build a response_item message line."""
    return _line(
        {
            "timestamp": ts,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text", "text": text}],
            },
        }
    )


def _write(path: Path, *parts: bytes) -> int:
    """Write a rollout file; return its size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(parts)
    path.write_bytes(data)
    return len(data)


def _rollout(home: Path, day: str, stamp: str, sid: str, seg: str = "") -> Path:
    """Compute a rollout path under a Codex home."""
    suffix = f"_{seg}" if seg else ""
    y, m, d = day.split("/")
    return home / "sessions" / y / m / d / (
        f"rollout-{y}-{m}-{d}T{stamp}-{sid}{suffix}.jsonl"
    )


@pytest.fixture
def chain(tmp_path: Path) -> dict:
    """A base + 2 segment chain; the base has bytes past the offset."""
    home = tmp_path / ".codex"
    cwd = str(tmp_path / "proj")
    base = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    kept = [
        _meta(cwd, None),
        _msg("user", "BASE question one"),
        _msg("assistant", "BASE answer one"),
    ]
    abandoned = [_msg("user", "ABANDONED interrupted turn")]
    _write(base, *kept, *abandoned)
    base_offset = len(b"".join(kept))

    seg1 = _rollout(home, "2026/11/14", "16-38-20", SESSION, SEG1)
    seg1_parts = [
        _meta(cwd, (SESSION, base_offset)),
        _msg("user", "SEG1 question two"),
        _msg("assistant", "SEG1 answer two"),
    ]
    seg1_size = _write(seg1, *seg1_parts)

    seg2 = _rollout(home, "2026/11/16", "19-51-16", SESSION, SEG2)
    _write(
        seg2,
        _meta(cwd, (SEG1, seg1_size)),
        _msg("user", "SEG2 final question", "2026-11-30T02:27:11.000Z"),
        _msg("assistant", "SEG2 final answer", "2026-11-30T02:27:15.000Z"),
    )
    return {"home": home, "base": base, "seg1": seg1, "seg2": seg2,
            "tmp": tmp_path}


def _texts(lines) -> list[str]:
    """Extract message texts from history lines."""
    out = []
    for line in lines:
        data = json.loads(line)
        if data["type"] == "response_item":
            out.append(data["payload"]["content"][0]["text"])
    return out


def test_parse_segment_and_base_names() -> None:
    """Segment names yield the thread id, never the segment id."""
    seg = f"rollout-2026-11-14T16-38-20-{SESSION}_{SEG1}.jsonl"
    base = f"rollout-2026-11-07T07-58-09-{SESSION}.jsonl"
    parsed = parse_codex_rollout_name(seg)
    assert parsed is not None and parsed.is_segment
    assert (parsed.thread_id, parsed.rollout_id) == (SESSION, SEG1)
    parsed_base = parse_codex_rollout_name(base)
    assert parsed_base is not None and not parsed_base.is_segment
    assert is_codex_segment_file(seg) and not is_codex_segment_file(base)
    assert codex_thread_id_from_filename(seg[:-6]) == SESSION
    assert get_session_uuid(seg) == SESSION
    assert get_session_uuid(seg[:-6]) == SESSION
    assert get_session_uuid(base) == SESSION
    assert parse_codex_rollout_name("notes.jsonl") is None


def test_full_history_in_order_respecting_offsets(chain: dict) -> None:
    """The chain is read base-first, cut at each end_byte_offset."""
    history = resolve_codex_history(chain["base"])
    assert [link.path for link in history.links] == [
        chain["base"], chain["seg1"], chain["seg2"]
    ]
    assert history.links[-1].end_byte_offset is None
    lines = list(history.iter_text_lines())
    assert _texts(lines) == [
        "BASE question one", "BASE answer one",
        "SEG1 question two", "SEG1 answer two",
        "SEG2 final question", "SEG2 final answer",
    ]
    metas = [ln for ln in lines if json.loads(ln)["type"] == "session_meta"]
    assert len(metas) == 1
    assert "history_base" not in json.loads(metas[0])["payload"]


def test_any_link_resolves_to_newest(chain: dict) -> None:
    """Starting from a middle segment still reads the whole session."""
    history = resolve_codex_history(chain["seg1"])
    assert history.newest_path == chain["seg2"]
    assert history.base_path == chain["base"]


def test_non_paginated_reads_file_unchanged(tmp_path: Path) -> None:
    """A plain rollout resolves to itself and reads byte-identically."""
    path = tmp_path / ".codex/sessions/2026/07/16" / (
        f"rollout-2026-07-16T20-41-57-{SESSION}.jsonl"
    )
    path.parent.mkdir(parents=True)
    plain = json.dumps({"type": "session_meta", "payload": {"id": SESSION}})
    path.write_text(f"{plain}\nnot json\n\n", encoding="utf-8")
    history = resolve_codex_history(path)
    assert len(history.links) == 1 and not history.is_paginated
    assert "".join(iter_codex_history_lines(path)) == path.read_text()


def test_missing_link_fails_loudly(chain: dict) -> None:
    """A missing middle segment names the missing rollout id."""
    chain["seg1"].unlink()
    with pytest.raises(CodexHistoryChainError, match=SEG1):
        resolve_codex_history(chain["base"])


def test_offset_past_end_fails(chain: dict) -> None:
    """A truncated parent cannot silently shorten the history."""
    data = chain["seg1"].read_bytes()
    chain["seg1"].write_bytes(data[: len(data) // 2])
    with pytest.raises(CodexHistoryChainError, match="has only"):
        resolve_codex_history(chain["base"])


def test_offset_mid_line_fails(chain: dict) -> None:
    """An offset that does not end a whole line is rejected."""
    data = chain["seg1"].read_bytes()
    chain["seg1"].write_bytes(data[:-1] + b" \n")
    with pytest.raises(CodexHistoryChainError, match="mid-line"):
        resolve_codex_history(chain["base"])


def test_thread_files_lists_every_link(chain: dict) -> None:
    """All of a session's files are found (for move/delete)."""
    assert codex_thread_files(chain["base"]) == sorted(
        [chain["base"], chain["seg1"], chain["seg2"]]
    )


def test_parent_found_in_archived_sessions(chain: dict) -> None:
    """A link moved to archived_sessions still resolves."""
    archived = chain["home"] / "archived_sessions" / chain["seg1"].name
    archived.parent.mkdir(parents=True)
    chain["seg1"].rename(archived)
    history = resolve_codex_history(chain["base"])
    assert history.links[1].path == archived


def test_paginated_fork_uses_newest_meta(chain: dict) -> None:
    """A fork inheriting another thread's history keeps its own meta."""
    seg2_size = chain["seg2"].stat().st_size
    fork = _rollout(chain["home"], "2026/11/20", "10-00-00", FORK)
    _write(
        fork,
        _meta("/fork/cwd", (SEG2, seg2_size), sid=FORK),
        _msg("user", "FORK question"),
    )
    lines = list(resolve_codex_history(fork).iter_text_lines())
    metas = [json.loads(ln) for ln in lines
             if json.loads(ln)["type"] == "session_meta"]
    assert [m["payload"]["id"] for m in metas] == [FORK]
    assert _texts(lines)[0] == "BASE question one"
    assert _texts(lines)[-1] == "FORK question"


@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
def test_view_keeps_first_inherited_message_after_fork_meta(chain: dict, ending: bytes) -> None:
    """A metadata-only fork may have no newline before the inherited records."""
    import subprocess
    import sys

    fork = _rollout(chain["home"], "2026/11/20", "10-00-00", FORK)
    meta = _meta("/fork/cwd", (SEG2, chain["seg2"].stat().st_size), sid=FORK)
    _write(fork, meta.rstrip(b"\n") + ending)

    output = subprocess.check_output(
        [sys.executable, "-m", "claude_code_tools.codex_history_chain", str(fork)],
        timeout=30,
    )
    records = [json.loads(line) for line in output.splitlines()]
    assert records == [json.loads(line) for line in iter_codex_history_lines(fork)]


def test_port_includes_every_segment(chain: dict) -> None:
    """Porting the base file carries the final segment's messages."""
    claude_home = chain["tmp"] / ".claude"
    new_id, out = port_codex_session_to_claude(chain["base"], claude_home)
    body = out.read_text()
    assert "SEG2 final answer" in body and "SEG1 question two" in body
    assert "BASE question one" in body
    assert "ABANDONED" not in body
    first = json.loads(body.splitlines()[0])
    assert first["sessionId"] == new_id


def test_port_missing_link_is_user_error(chain: dict) -> None:
    """A broken chain is a reported port failure, never partial."""
    chain["seg1"].unlink()
    with pytest.raises(PortSessionError, match=SEG1):
        port_codex_session(chain["base"], claude_home=str(chain["tmp"]))
    assert not (chain["tmp"] / "projects").exists()


def test_segment_with_torn_meta_fails(chain: dict) -> None:
    """A newest segment whose first line is torn is not a full history."""
    data = chain["seg2"].read_bytes()
    chain["seg2"].write_bytes(data[:40] + b"\n" + data.split(b"\n", 1)[1])
    with pytest.raises(CodexHistoryChainError, match="no readable"):
        resolve_codex_history(chain["base"])


def test_thread_files_relative_path_not_duplicated(
    chain: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative input path is not listed twice (delete would fail)."""
    monkeypatch.chdir(chain["base"].parent)
    files = codex_thread_files(Path(chain["base"].name))
    assert len(files) == 3 and len(set(files)) == 3


def test_write_flat_history(chain: dict) -> None:
    """A paginated session is written as one standalone rollout."""
    dest = chain["tmp"] / "flat.jsonl"
    write_flat_codex_history(chain["base"], dest)
    lines = dest.read_text().splitlines()
    metas = [json.loads(ln) for ln in lines
             if json.loads(ln)["type"] == "session_meta"]
    assert len(metas) == 1
    assert "history_base" not in metas[0]["payload"]
    assert "history_mode" not in metas[0]["payload"]
    assert _texts(lines)[-1] == "SEG2 final answer"
    assert "ABANDONED" not in dest.read_text()
    flat = resolve_codex_history(dest)
    assert not flat.is_paginated and is_codex_single_file(dest)


def test_write_flat_broken_chain_keeps_dest(chain: dict) -> None:
    """A broken chain leaves an existing destination untouched."""
    dest = chain["tmp"] / "flat.jsonl"
    dest.write_text("previous export\n")
    chain["seg1"].unlink()
    with pytest.raises(CodexHistoryChainError):
        write_flat_codex_history(chain["base"], dest)
    assert dest.read_text() == "previous export\n"


def test_write_flat_plain_is_copy(tmp_path: Path) -> None:
    """A non-paginated rollout is copied byte for byte."""
    src = tmp_path / f"rollout-2026-07-16T20-41-57-{SESSION}.jsonl"
    src.write_bytes(b'{"type":"session_meta","payload":{"id":"x"}}\nraw\n')
    dest = tmp_path / "copy.jsonl"
    write_flat_codex_history(src, dest)
    assert dest.read_bytes() == src.read_bytes()


def test_single_file_detection(chain: dict) -> None:
    """Only a self-contained rollout may be rewritten in place."""
    assert not is_codex_single_file(chain["base"])
    assert not is_codex_single_file(chain["seg2"])
    chain["seg1"].unlink()
    assert not is_codex_single_file(chain["base"])


def test_user_message_count_spans_chain(chain: dict) -> None:
    """User-message counts cover every segment."""
    assert count_user_messages(chain["base"], "codex") == 3


def test_rollover_labels_name_inherited_lines(chain: dict) -> None:
    """Rollover says how much of a parent file the child inherits."""
    expanded = expand_codex_history_files([(chain["base"], "original")])
    assert [p for p, _ in expanded] == [
        chain["base"], chain["seg1"], chain["seg2"]
    ]
    assert expanded[1][1].endswith("(inherits only lines 1-3 of the previous file)")
    assert expanded[2][1] == "codex history segment"


def test_finder_export_broken_chain_keeps_old_export(chain: dict) -> None:
    """Re-exporting a broken chain does not truncate the last export."""
    dest = chain["tmp"] / "export.txt"
    dest.write_text("last good export\n")
    chain["seg1"].unlink()
    handle_export_session(str(chain["base"]), dest_override=str(dest))
    assert dest.read_text() == "last good export\n"


def test_write_flat_refuses_own_file(chain: dict) -> None:
    """Copying a session onto its own base file is refused."""
    before = chain["base"].read_bytes()
    with pytest.raises(ValueError, match="own file"):
        write_flat_codex_history(chain["base"], chain["base"])
    assert chain["base"].read_bytes() == before


def test_write_flat_keeps_permissions(chain: dict) -> None:
    """The flat copy has the base file's permissions, not the umask's."""
    chain["base"].chmod(0o600)
    dest = chain["tmp"] / "flat.jsonl"
    write_flat_codex_history(chain["base"], dest)
    assert dest.stat().st_mode & 0o777 == 0o600


def test_archived_copy_does_not_shadow_given_file(chain: dict) -> None:
    """A stale archived copy of the newest rollout is not read instead."""
    archived = chain["home"] / "archived_sessions" / chain["seg2"].name
    archived.parent.mkdir(parents=True)
    archived.write_bytes(chain["seg2"].read_bytes().split(b"\n")[0] + b"\n")
    history = resolve_codex_history(chain["seg2"])
    assert history.newest_path == chain["seg2"]
    assert _texts(history.iter_text_lines())[-1] == "SEG2 final answer"


def test_delete_relative_path_lists_base_once(
    chain: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path does not schedule the base twice for deletion."""
    from claude_code_tools.delete_session import session_files_to_delete

    monkeypatch.chdir(chain["base"].parent)
    files = session_files_to_delete(Path(chain["base"].name))
    assert len(files) == 3
    assert len({f.absolute() for f in files}) == 3


def test_copy_outside_home_ignores_live_rollouts(chain: dict) -> None:
    """A copied base outside a Codex home never reaches the live chain."""
    from claude_code_tools.delete_session import session_files_to_delete

    copy = chain["tmp"] / chain["base"].name  # tmp holds .codex below it
    copy.write_bytes(chain["base"].read_bytes())
    assert codex_thread_files(copy) == [copy]
    assert session_files_to_delete(copy) == [copy]


def test_flat_copy_mode_is_most_restrictive(chain: dict) -> None:
    """A private link keeps the flat copy private."""
    chain["base"].chmod(0o644)
    chain["seg2"].chmod(0o600)
    dest = chain["tmp"] / "flat.jsonl"
    write_flat_codex_history(chain["base"], dest)
    assert dest.stat().st_mode & 0o777 == 0o600


def test_live_base_listed_before_archived_copy(chain: dict) -> None:
    """A stale archived base sorts after the live one."""
    archived = chain["home"] / "archived_sessions" / chain["base"].name
    archived.parent.mkdir(parents=True)
    archived.write_bytes(chain["base"].read_bytes()[:10])
    files = codex_thread_files(chain["seg2"])
    bases = [f for f in files if not is_codex_segment_file(f)]
    assert bases == [chain["base"], archived]


def test_dotdot_path_listed_once(chain: dict) -> None:
    """A path spelled with .. is the same file, listed once."""
    day = chain["base"].parent
    odd = day / ".." / day.name / chain["base"].name
    assert len(codex_thread_files(odd)) == 3


def test_copy_segment_names_copy_after_base(chain: dict) -> None:
    """Copying by segment path yields a base-named, readable file."""
    from claude_code_tools.find_codex_session import copy_session_file

    out = chain["tmp"] / "out"
    out.mkdir()
    copy_session_file(str(chain["seg2"]), dest_override=str(out) + "/", silent=True)
    copied = out / chain["base"].name
    assert copied.exists()
    assert _texts(resolve_codex_history(copied).iter_text_lines())[-1] == (
        "SEG2 final answer"
    )


def test_dir_named_sessions_is_not_a_codex_home(tmp_path: Path) -> None:
    """Only Codex's exact layout counts as a home for sibling search."""
    live_home = tmp_path / "sessions" / "project" / ".codex"
    live = _rollout(live_home, "2026/11/07", "07-58-09", SESSION)
    _write(live, _meta("/x", None), _msg("user", "live"))
    backup_dir = tmp_path / "sessions" / "backups"
    backup_dir.mkdir(parents=True)
    backup = backup_dir / live.name
    backup.write_bytes(live.read_bytes())
    assert codex_thread_files(backup) == [backup]


def test_copy_follows_destination_symlink(chain: dict) -> None:
    """A symlinked destination has its target updated, like copy2."""
    target = chain["tmp"] / "real.jsonl"
    target.write_text("old\n")
    link = chain["tmp"] / "link.jsonl"
    link.symlink_to(target)
    write_flat_codex_history(chain["base"], link)
    assert link.is_symlink()
    assert "SEG2 final answer" in target.read_text()


def test_export_all_sees_messages_only_in_segments(tmp_path: Path) -> None:
    """A metadata-only base with messages in a segment is exportable."""
    from claude_code_tools.export_all import is_valid_codex_session

    home = tmp_path / ".codex"
    base = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    size = _write(base, _meta("/x", None))
    seg = _rollout(home, "2026/11/14", "16-38-20", SESSION, SEG1)
    _write(seg, _meta("/x", (SESSION, size)), _msg("user", "only here"))
    assert is_valid_codex_session(base)


def test_rpc_copy_reports_broken_chain(chain: dict) -> None:
    """The finder's copy RPC reports a broken chain as an error."""
    import subprocess
    import sys

    chain["seg1"].unlink()
    request = {
        "action": "copy",
        "agent": "codex",
        "file_path": str(chain["base"]),
        "dest": str(chain["tmp"] / "copy.jsonl"),
    }
    out = subprocess.run(
        [sys.executable, "-m", "claude_code_tools.action_rpc"],
        input=json.dumps(request), capture_output=True, text=True,
        timeout=60,
    )
    reply = json.loads(out.stdout.strip().splitlines()[-1])
    assert reply["status"] == "error" and SEG1 in reply["message"]
    assert not (chain["tmp"] / "copy.jsonl").exists()


def test_write_flat_refuses_read_only_destination(chain: dict) -> None:
    """A read-only existing destination is not silently replaced."""
    dest = chain["tmp"] / "backup.jsonl"
    dest.write_text("keep me\n")
    dest.chmod(0o444)
    with pytest.raises(PermissionError):
        write_flat_codex_history(chain["base"], dest)
    assert dest.read_text() == "keep me\n"


def test_snapshot_reuses_one_listing(chain: dict) -> None:
    """Inside a snapshot a later segment is invisible; outside, seen."""
    from claude_code_tools.codex_history_chain import codex_listing_snapshot

    seg3_id = "01a1f111-0000-7000-8000-000000000003"
    with codex_listing_snapshot():
        assert resolve_codex_history(chain["base"]).newest_path == chain["seg2"]
        seg3 = _rollout(chain["home"], "2026/11/20", "10-00-00", SESSION, seg3_id)
        _write(
            seg3,
            _meta("/x", (SEG2, chain["seg2"].stat().st_size)),
            _msg("user", "SEG3"),
        )
        assert resolve_codex_history(chain["base"]).newest_path == chain["seg2"]
    assert resolve_codex_history(chain["base"]).newest_path == seg3


def test_root_segment_without_history_base_is_valid(tmp_path: Path) -> None:
    """A revert to before turn one writes a segment with no parent."""
    home = tmp_path / ".codex"
    base = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    _write(base, _meta("/x", None), _msg("user", "reverted away"))
    seg = _rollout(home, "2026/11/14", "16-38-20", SESSION, SEG1)
    _write(seg, _meta("/x", None), _msg("user", "fresh start"))
    history = resolve_codex_history(base)
    assert [link.path for link in history.links] == [seg]
    assert _texts(history.iter_text_lines()) == ["fresh start"]


@pytest.fixture
def rewound(tmp_path: Path) -> dict:
    """A session rewound to before its first turn (a root segment)."""
    home = tmp_path / ".codex"
    base = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    _write(base, _meta("/x", None), _msg("user", "reverted away"))
    seg = _rollout(home, "2026/11/14", "16-38-20", SESSION, SEG1)
    _write(seg, _meta("/x", None), _msg("user", "fresh start"))
    return {"home": home, "base": base, "seg": seg, "tmp": tmp_path}


def test_root_segment_history_is_not_the_base(rewound: dict) -> None:
    """Readers follow the root segment, never the abandoned base."""
    history = resolve_codex_history(rewound["base"])
    assert history.is_paginated and not is_codex_single_file(rewound["base"])
    assert "fresh start" in "".join(iter_codex_history_lines(rewound["base"]))
    assert "reverted away" not in "".join(
        iter_codex_history_lines(rewound["base"])
    )


def test_copy_onto_abandoned_base_is_refused(rewound: dict) -> None:
    """Copying the session onto its own (abandoned) base is refused."""
    before = rewound["base"].read_bytes()
    with pytest.raises(ValueError, match="own file"):
        write_flat_codex_history(rewound["base"], rewound["base"])
    assert rewound["base"].read_bytes() == before


def test_move_rewound_session_moves_root_segment(rewound: dict) -> None:
    """move-account carries the live root segment, not just the base."""
    from claude_code_tools.move_account import (
        move_codex_session_between_homes,
    )

    dst = rewound["tmp"] / ".codex-target"
    (dst / "sessions").mkdir(parents=True)
    result = move_codex_session_between_homes(
        rewound["base"], rewound["home"], dst
    )
    assert result.files_moved == 2
    assert not rewound["seg"].exists()
    moved = resolve_codex_history(result.dest_file)
    assert _texts(moved.iter_text_lines()) == ["fresh start"]


def test_finder_search_reads_root_segment(rewound: dict) -> None:
    """Keyword search sees messages written after a full rewind."""
    from claude_code_tools.find_codex_session import search_keywords_in_file

    assert search_keywords_in_file(rewound["base"], ["fresh start"])[0]
    assert not search_keywords_in_file(rewound["base"], ["reverted away"])[0]


def test_bounded_read_never_reads_past_cut(tmp_path: Path) -> None:
    """A huge record past a link's cut is not read into memory."""
    from claude_code_tools.codex_history_chain import (
        ChainLink,
        _iter_bounded_lines,
    )

    path = tmp_path / "parent.jsonl"
    path.write_bytes(b"short\n" + b"x" * (1 << 20) + b"\n")
    lines = list(_iter_bounded_lines(ChainLink(path, 6)))
    assert lines == [b"short\n"]


def test_menu_delete_removes_every_link(chain: dict) -> None:
    """The session menu's delete removes all of a session's files."""
    from claude_code_tools.session_menu_cli import execute_action

    execute_action(
        "delete", "codex", chain["base"], str(chain["tmp"]), session_id=SESSION
    )
    assert not any(
        p.exists() for p in (chain["base"], chain["seg1"], chain["seg2"])
    )


def test_copy_onto_another_chains_base_is_refused(chain: dict) -> None:
    """A flat copy never replaces a link of another session chain."""
    import shutil

    other_home = chain["tmp"] / ".codex2"
    for link in (chain["base"], chain["seg1"], chain["seg2"]):
        target = other_home / link.relative_to(chain["home"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(link, target)
    other_base = other_home / chain["base"].relative_to(chain["home"])
    before = other_base.read_bytes()
    with pytest.raises(ValueError, match="part of a Codex session chain"):
        write_flat_codex_history(chain["base"], other_base)
    assert other_base.read_bytes() == before


def test_rpc_copy_reports_refused_copy(chain: dict) -> None:
    """A copy refused by the overwrite guard is an RPC error."""
    import shutil
    import subprocess
    import sys

    other_home = chain["tmp"] / ".codex2"
    for link in (chain["base"], chain["seg1"], chain["seg2"]):
        target = other_home / link.relative_to(chain["home"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(link, target)
    other_base = other_home / chain["base"].relative_to(chain["home"])
    before = other_base.read_bytes()
    request = {
        "action": "copy",
        "agent": "codex",
        "file_path": str(chain["base"]),
        "dest": str(other_base),
    }
    out = subprocess.run(
        [sys.executable, "-m", "claude_code_tools.action_rpc"],
        input=json.dumps(request), capture_output=True, text=True,
        timeout=60,
    )
    reply = json.loads(out.stdout.strip().splitlines()[-1])
    assert reply["status"] == "error"
    assert "part of a Codex session chain" in reply["message"]
    assert other_base.read_bytes() == before


def _select_leaf(home: Path, leaf: Path) -> None:
    """Record the selected rollout for the stable thread in native SQLite."""
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY, rollout_path TEXT)"
        )
        db.execute(
            "INSERT OR REPLACE INTO threads VALUES (?, ?)", (SESSION, str(leaf))
        )


class SelectedBranch(NamedTuple):
    """Paths in a native paginated thread after switching branches."""

    home: Path
    base: Path
    middle: Path
    leaf: Path
    sibling: Path


@pytest.fixture
def selected_branch(tmp_path: Path) -> SelectedBranch:
    """Build the selected and abandoned lineages from blucca's port fixture."""
    home = tmp_path / ".codex"
    base = _rollout(home, "2026/11/07", "07-58-09", SESSION)
    kept = _meta("/repo", None) + _msg("user", "earlier λ diagnosis")
    _write(base, kept, _msg("user", "discarded base tail"))
    middle = _rollout(home, "2026/11/14", "16-38-20", SESSION, SEG1)
    size = _write(
        middle, _meta("/repo", (SESSION, len(kept))), _msg("assistant", "middle answer")
    )
    # A single-ID leaf can have a rollout ID distinct from its stable thread.
    leaf = _rollout(home, "2026/11/16", "19-51-16", SEG2)
    _write(
        leaf, _meta("/repo", (SEG1, size)),
        _msg("user", "selected question"), _msg("assistant", "selected answer"),
    )
    sibling = _rollout(home, "2026/11/20", "10-00-00", SESSION, FORK)
    _write(sibling, _meta("/repo", (SEG1, size)), _msg("user", "abandoned sibling"))
    _select_leaf(home, leaf)
    return SelectedBranch(home, base, middle, leaf, sibling)


def test_native_selected_leaf_and_utf8_cutoff(
    selected_branch: SelectedBranch,
) -> None:
    """An abandoned newer sibling cannot replace SQLite's selected lineage."""
    _, base, middle, leaf, sibling = selected_branch
    for entry in (base, sibling, leaf):
        history = resolve_codex_history(entry, use_selected_rollout=True)
        assert [link.path for link in history.links] == [base, middle, leaf]
        assert _texts(history.iter_text_lines()) == [
            "earlier λ diagnosis", "middle answer",
            "selected question", "selected answer",
        ]


def test_native_selection_change_between_port_passes(
    selected_branch: SelectedBranch,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Both port passes read the leaf selected at the start of the port."""
    from claude_code_tools import port_codex_to_claude as port

    home, base, _, _, sibling = selected_branch
    original_scan = port._scan_rollout

    def change_after_scan(
        history: CodexHistory,
    ) -> tuple[int | None, tuple[int, int | None, str] | None, int]:
        result = original_scan(history)
        _select_leaf(home, sibling)
        return result

    monkeypatch.setattr(port, "_scan_rollout", change_after_scan)
    _, output = port_codex_session_to_claude(base, tmp_path / ".claude")
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [row["message"]["content"][0]["text"] for row in rows] == [
        "earlier λ diagnosis", "middle answer", "selected question", "selected answer",
    ]
    history = resolve_codex_history(selected_branch.leaf, use_selected_rollout=True)
    assert history.newest_path == sibling


def test_ambiguous_immutable_ancestor(
    selected_branch: SelectedBranch,
) -> None:
    """Two distinct rollouts with the referenced immutable ID are ambiguous."""
    duplicate = _rollout(selected_branch.home, "2026/11/15", "16-38-20", SESSION, SEG1)
    _write(duplicate, _meta("/repo", None), _msg("assistant", "wrong ancestor"))
    with pytest.raises(CodexHistoryChainError, match=SEG1):
        resolve_codex_history(selected_branch.base, use_selected_rollout=True)


def test_live_writer_overrides_sqlite_selection(
    selected_branch: SelectedBranch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer on the base wins even when SQLite points at a later segment."""
    from claude_code_tools import codex_live_rollout

    def live_writer(home: Path, thread_id: str) -> Path:
        assert home == selected_branch.home
        assert thread_id == SESSION
        return selected_branch.base

    monkeypatch.setattr(codex_live_rollout, "live_rollout_path", live_writer)
    history = resolve_codex_history(selected_branch.sibling, use_selected_rollout=True)
    assert [link.path for link in history.links] == [selected_branch.base]
    assert not is_codex_single_file(selected_branch.base)


def test_port_command_uses_stable_id_and_sqlite_leaf(
    selected_branch: SelectedBranch, tmp_path: Path
) -> None:
    """Port the selected transcript through the CLI lookup by stable thread ID."""
    from click.testing import CliRunner

    from claude_code_tools.aichat import main
    from claude_code_tools.resolve_session import resolve

    home = selected_branch.home
    record, = resolve(SESSION, "codex", home).records
    assert Path(record.session_file) == selected_branch.base
    dest = tmp_path / "claude"
    dest.mkdir()
    result = CliRunner().invoke(
        main, ["port", SESSION, "--codex-home", str(home), "--claude-home", str(dest)]
    )
    assert result.exit_code == 0, result.output
    output, = dest.rglob("*.jsonl")
    messages = [
        json.loads(line)["message"]["content"][0]["text"]
        for line in output.read_text().splitlines()
    ]
    assert messages == [
        "earlier λ diagnosis", "middle answer", "selected question", "selected answer"
    ]


def test_missing_selected_leaf_rejects_abandoned_sibling(
    selected_branch: SelectedBranch, tmp_path: Path
) -> None:
    """A stale paginated database row cannot authorize a different lineage."""
    selected_branch.leaf.unlink()
    with pytest.raises(CodexHistoryChainError, match="selected rollout"):
        port_codex_session_to_claude(selected_branch.base, tmp_path / "claude")
    assert not (tmp_path / "claude").exists()


def test_disk_only_selection_after_database_damage(
    selected_branch: SelectedBranch,
) -> None:
    """Disk recovery requires one leaf, including a single-ID reverted rollout."""
    (selected_branch.home / "state_5.sqlite").write_bytes(b"damaged")
    with pytest.raises(CodexHistoryChainError, match="2 leaves"):
        resolve_codex_history(selected_branch.base, use_selected_rollout=True)
    selected_branch.sibling.unlink()
    history = resolve_codex_history(selected_branch.base, use_selected_rollout=True)
    assert history.newest_path == selected_branch.leaf


def test_copied_database_cannot_select_another_home(
    selected_branch: SelectedBranch, tmp_path: Path
) -> None:
    """An absolute path left in a copied database cannot supply foreign turns."""
    import shutil

    copy = tmp_path / "backup"
    shutil.copytree(selected_branch.home, copy)
    base = copy / selected_branch.base.relative_to(selected_branch.home)
    with pytest.raises(CodexHistoryChainError, match="outside Codex home"):
        resolve_codex_history(base, use_selected_rollout=True)


def test_uppercase_db_row_overrides_disk_descendant(chain: dict) -> None:
    """An uppercase indexed UUID can select a base with abandoned descendants."""
    _select_leaf(chain["home"], chain["base"])
    with sqlite3.connect(chain["home"] / "state_5.sqlite") as db:
        db.execute("UPDATE threads SET id = upper(id)")
    history = resolve_codex_history(chain["seg2"], use_selected_rollout=True)
    assert [link.path for link in history.links] == [chain["base"]]


def test_single_id_leaf_preserves_same_thread_base_metadata(
    selected_branch: SelectedBranch, tmp_path: Path
) -> None:
    """A reverted filename alone does not make the stable thread a fork."""
    leaf = selected_branch.leaf
    leaf.write_bytes(leaf.read_bytes().replace(b"/repo", b"/later"))
    _, output = port_codex_session_to_claude(selected_branch.base, tmp_path / "claude")
    first = json.loads(output.read_text().splitlines()[0])
    assert first["cwd"] == "/repo"


def test_base_port_rejects_foreign_segment_name(
    selected_branch: SelectedBranch,
) -> None:
    """A dual-ID segment must name its stable thread in both header and filename."""
    home, base, _, leaf, _ = selected_branch
    foreign = _rollout(home, "2026/11/16", "19-51-17", FORK, SEG2)
    leaf.rename(foreign)
    _select_leaf(home, foreign)
    target = home.parent / "claude"
    with pytest.raises(CodexHistoryChainError, match="does not belong"):
        port_codex_session_to_claude(base, target)
    assert not target.exists()


def test_uppercase_child_header_wins_over_inherited_metadata(tmp_path: Path) -> None:
    """An uppercase child ID still identifies its own header in an inline fork."""
    from claude_code_tools.port_codex_to_claude import harvest_rollout_meta

    path = _rollout(tmp_path, "2026/11/16", "19-51-17", SEG2.upper())
    header = {"type": "session_meta", "payload": {"id": SESSION, "cwd": "/parent"}}
    child = {"type": "session_meta", "payload": {"id": SEG2.upper(), "cwd": "/child"}}
    _write(path, _line(header), _line(child))
    meta = harvest_rollout_meta(path)
    assert meta["source_id"] == SEG2.upper()
    assert meta["cwd"] == "/child"
