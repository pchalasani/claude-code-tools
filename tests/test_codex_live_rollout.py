"""Exercise native flock and writable-rollout selection in a temporary Codex home."""

import json
import shutil
from pathlib import Path
from uuid import uuid4

import pytest

from claude_code_tools.codex_live_rollout import live_rollout_path


def test_no_writer_lock(tmp_path: Path) -> None:
    """Older Codex homes can use ordinary history selection."""
    assert live_rollout_path(tmp_path, str(uuid4())) is None


def test_writer_lock_and_multiple_rollouts(tmp_path: Path) -> None:
    """Select only the owner's writable rollout for this thread, including archives."""
    fcntl = pytest.importorskip("fcntl")
    if not shutil.which("lsof"):
        pytest.skip("writer descriptor inspection requires lsof")
    thread_id = str(uuid4())
    home = tmp_path / "linked-home"
    physical = tmp_path / "home"
    physical.mkdir()
    home.symlink_to(physical, target_is_directory=True)
    locks = home / "thread-writer-locks"
    locks.mkdir()
    lock = locks / f"{thread_id}.lock"
    lock.touch()
    assert live_rollout_path(home, thread_id) is None

    def rollout(directory: str, owner: str) -> Path:
        root = home / directory
        root.mkdir(exist_ok=True)
        path = root / f"rollout-2026-11-20T01-02-03-{uuid4()}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {"id": owner}}))
        return path

    target = rollout("archived_sessions", thread_id)
    other = rollout("sessions", str(uuid4()))
    sibling = rollout("sessions", thread_id)
    with lock.open("r+") as handle, other.open("a"), sibling.open("r"):
        fcntl.flock(handle, fcntl.LOCK_EX)
        with target.open("a"):
            assert live_rollout_path(home, thread_id) == target
            with (
                sibling.open("a"),
                pytest.raises(ValueError, match="writable rollouts=2"),
            ):
                live_rollout_path(home, thread_id)
        with pytest.raises(ValueError, match="writable rollouts=0"):
            live_rollout_path(home, thread_id)
