"""One integrated native-0.171 contract fixture for the actual 274 port path."""
import pytest
import json
import os
import sqlite3
from unittest import mock
from pathlib import Path
from claude_code_tools.codex_rollout_history import iter_rollout_records, RolloutHistoryError, extract_session_id_from_filename, selected_rollout
from claude_code_tools.resolve_session import resolve
from claude_code_tools.port_codex_to_claude import harvest_rollout_meta, port_codex_session_to_claude
from claude_code_tools import port_codex_to_claude as port_module

def test_stable_thread_selected_lineage_and_new_port(tmp_path):
    state = tmp_path / 'native-history'
    state.mkdir()
    home = state / 'codex'
    sessions = home / 'sessions/2026/11/30'
    sessions.mkdir(parents=True)
    claude = state / 'claude'
    claude.mkdir()
    ids = [f'{i:08x}-0000-4000-8000-000000000000' for i in range(1, 10)]
    stable, b, c, d, abandoned, inline, broken, broken_rollout, missing = ids

    def record(role, text):
        return {'type': 'response_item', 'timestamp': '2026-11-30T02:27:00Z', 'payload': {'type': 'message', 'role': role, 'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': text}]}}

    def meta(owner, parent=None, cwd='ancestor', paginated=True):
        payload = {'id': owner, 'session_id': owner, 'timestamp': '2026-11-30T02:27:00Z', 'cwd': str(state / cwd), 'git': {'branch': cwd}}
        if paginated:
            payload['history_mode'] = 'paginated'
        if parent:
            payload['history_base'] = {'thread_id': parent[0], 'end_ordinal_exclusive': parent[1], 'end_byte_offset': parent[2]}
        return {'type': 'session_meta', 'timestamp': '2026-11-30T02:27:00Z', 'payload': payload}

    def encode(rows):
        return b''.join(((json.dumps(x, ensure_ascii=False) + '\n').encode() for x in rows))

    def write(rollout_id, rows, segment=True):
        suffix = stable + '_' + rollout_id if segment else rollout_id
        p = sessions / f'rollout-2026-11-30T02-27-00-{suffix}.jsonl'
        p.write_bytes(encode(rows))
        return p
    base_prefix = [meta(stable), record('user', 'earlier λ diagnosis'), record('assistant', 'original decisive answer')]
    base = write(stable, base_prefix + [record('assistant', 'DISCARDED_BASE_TAIL')], False)
    p1_prefix = [meta(stable, (stable, 3, len(encode(base_prefix)))), record('user', 'first resumed check'), record('assistant', 'first resumed answer')]
    p1 = write(b, p1_prefix + [record('assistant', 'DISCARDED_SEGMENT_TAIL')])
    p2_prefix = [meta(stable, (b, 6, len(encode(p1_prefix)))), record('user', 'tool evidence review'), {'type': 'response_item', 'timestamp': '2026-11-30T02:26:00Z', 'payload': {'type': 'function_call_output', 'call_id': 'probe', 'output': 'late probe result λ'}}, record('assistant', 'tool diagnosis retained')]
    p2 = write(c, p2_prefix)
    leaf = write(d, [meta(stable, (c, 10, len(encode(p2_prefix))), cwd='selected-review'), record('user', 'Round109 reviewer current question'), record('assistant', 'current final answer November30')], False)
    sibling = write(abandoned, [meta(stable, (b, 6, len(encode(p1_prefix)))), record('user', 'ABANDONED_NEWER_BRANCH')])
    os.utime(sibling, (2000000000, 2000000000))
    originals = {p: p.read_bytes() for p in [base, p1, p2, leaf, sibling]}
    with sqlite3.connect(home / 'state_5.sqlite') as db:
        db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY,rollout_path TEXT,cwd TEXT,title TEXT,archived INTEGER,updated_at INTEGER)')
        db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)', (stable, str(leaf), str(state / 'selected-review'), 'selected native title', 0, 1))
    result = resolve(stable, 'codex', home)
    assert result.kind == 'single'
    assert result.records[0].session_id == stable
    assert result.records[0].session_file == str(leaf)
    metadata = harvest_rollout_meta(base)
    assert metadata['source_id'] == stable
    assert metadata['cwd'] == str(state / 'selected-review')
    assert metadata['branch'] == 'selected-review'
    records = list(iter_rollout_records(base))
    text = json.dumps(records, ensure_ascii=False)
    assert records[0]['payload']['cwd'] == str(state / 'selected-review')
    assert sum((x['type'] == 'session_meta' for x in records)) == 1
    assert 'earlier λ diagnosis' in text
    assert 'late probe result λ' in text
    assert 'current final answer November30' in text
    assert 'DISCARDED_' not in text
    assert 'ABANDONED_' not in text
    assert extract_session_id_from_filename(p1.name) == stable
    database = home / 'state_5.sqlite'
    held = home / 'state_5.sqlite.held'
    database.rename(held)
    try:
        with pytest.raises(RolloutHistoryError, match='2 leaves'):
            selected_rollout(base)
    finally:
        held.rename(database)
    prior = claude / 'prior-incomplete.jsonl'
    prior.write_text('existing incomplete destination\n')
    original_scan = port_module._scan_rollout

    def change_native_selection(*args, **kwargs):
        scanned = original_scan(*args, **kwargs)
        with sqlite3.connect(database) as db:
            db.execute('UPDATE threads SET rollout_path=? WHERE id=?', (str(sibling), stable))
        return scanned
    with mock.patch.object(port_module, '_scan_rollout', side_effect=change_native_selection):
        new_id, new_file = port_codex_session_to_claude(base, claude_home=claude)
    with sqlite3.connect(database) as db:
        db.execute('UPDATE threads SET rollout_path=? WHERE id=?', (str(leaf), stable))
    output = [json.loads(x) for x in new_file.read_text().splitlines()]
    out_text = json.dumps(output, ensure_ascii=False)
    actual_pair = [(x['message']['role'], ''.join((y['text'] for y in x['message']['content']))) for x in output[-2:]]
    leaf_rows = [json.loads(x) for x in leaf.read_text().splitlines()]
    expected_pair = [(x['payload']['role'], ''.join((y['text'] for y in x['payload']['content']))) for x in leaf_rows[-2:]]
    assert actual_pair == expected_pair
    assert 'current final answer November30' in out_text
    assert 'Round109 reviewer current question' in out_text
    assert 'late probe result λ' in out_text
    assert 'ABANDONED_' not in out_text
    assert 'DISCARDED_' not in out_text
    assert prior.read_text() == 'existing incomplete destination\n'
    assert new_file != prior
    assert {p: p.read_bytes() for p in originals} == originals
    inline_file = write(inline, [meta(inline, paginated=False), record('user', 'inline preserved')], False)
    with inline_file.open('ab') as f:
        f.write(b'bad json\n')
    assert list(iter_rollout_records(inline_file)) == [meta(inline, paginated=False), record('user', 'inline preserved')]
    bad = write(broken_rollout, [meta(broken, (missing, 3, 100)), record('user', 'must not port partial')], False)
    with sqlite3.connect(home / 'state_5.sqlite') as db:
        db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)', (broken, str(bad), str(state), 'broken', 0, 2))
    destinations = list(claude.rglob('*.jsonl'))
    with pytest.raises(RolloutHistoryError, match=missing):
        port_codex_session_to_claude(bad, claude_home=claude)
    assert destinations == list(claude.rglob('*.jsonl'))
