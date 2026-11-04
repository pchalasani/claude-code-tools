"""End to end: a real tmux server and a real, throwaway Rex server.

Both run in a temporary directory (TMUX_TMPDIR, ``rex -S unix://...`` with
its own state dir), so nothing the user runs is touched. Skipped when tmux
or rex is not installed.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from tmux2rex.build import Rex, build
from tmux2rex.config import Config
from tmux2rex.scan import load_inventory, scan
from tmux2rex.start import start

pytestmark = pytest.mark.skipif(
    not (shutil.which("tmux") and shutil.which("rex")),
    reason="needs tmux and the rex CLI",
)


def _wait(pred, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.3)
    return False


@pytest.fixture
def sandbox(monkeypatch):
    """Isolated tmux and Rex servers; torn down afterwards.

    The directory is short because Unix socket paths are limited to about
    104 bytes, and pytest's tmp_path is longer than that on macOS.
    """
    tmp_path = Path(tempfile.mkdtemp(prefix="t2r", dir="/tmp")).resolve()
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path / "tmux"))
    (tmp_path / "tmux").mkdir()
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.delenv("TMUX", raising=False)
    server = f"unix://{tmp_path}/rex.sock"
    subprocess.run(
        [
            "rex",
            "-S",
            server,
            "server",
            "start",
            "--state-dir",
            str(tmp_path / "rexstate"),
        ],
        check=True,
        capture_output=True,
    )
    yield tmp_path, server
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    subprocess.run(
        [
            "rex",
            "-S",
            server,
            "server",
            "stop",
            "--discard",
            "--state-dir",
            str(tmp_path / "rexstate"),
        ],
        capture_output=True,
    )
    shutil.rmtree(tmp_path, ignore_errors=True)


def test_scan_build_start(sandbox):
    tmp, server = sandbox
    work = tmp / "work dir"
    work.mkdir()
    marker = f"sleep {int(time.time()) % 1000 + 3001}"  # unique command line
    subprocess.run(
        [
            "tmux",
            "new-session",
            "-d",
            "-s",
            "t2r",
            "-x",
            "120",
            "-y",
            "30",
            "-c",
            str(work),
            "sh",
        ],
        check=True,
    )
    subprocess.run(
        ["tmux", "send-keys", "-t", "t2r", "echo PAST-OUTPUT-42", "Enter"], check=True
    )
    subprocess.run(
        [
            "tmux",
            "split-window",
            "-h",
            "-l",
            "40",
            "-t",
            "t2r",
            "-c",
            str(work),
            "sh",
            "-c",
            marker,
        ],
        check=True,
    )
    time.sleep(1)

    archive = tmp / "archive"
    entries = scan(archive, Config(tail_lines=50), {"t2r"})
    assert len(entries) == 2
    prog = next(e for e in entries if e["processes"])
    assert prog["processes"][0] == marker and prog["pane_current_path"] == str(work)
    shell = next(e for e in entries if not e["processes"])
    assert any("PAST-OUTPUT-42" in x for x in shell["tail_plain"])

    res = build(archive, load_inventory(archive), ["t2r"], False, server, None)
    assert res["ok"], res
    rep = res["sessions"][0]
    assert rep["blocks"] == 2 and rep["typed"] == 1

    rex = Rex(server=server)
    blocks = [
        b["block_id"] for b in rex("block", "ls", "-s", "t2r", "--json")["blocks"]
    ]
    texts = lambda: {b: rex.capture("t2r", b) or "" for b in blocks}  # noqa: E731
    assert _wait(lambda: any("PAST-OUTPUT-42" in t for t in texts().values()))
    queued = f"'cd '\\''{work}'\\'' && {marker}'"
    assert _wait(lambda: any(queued in t.replace("\n", "") for t in texts().values()))

    # still running in tmux: refused
    r = start(
        load_inventory(archive), "t2r", [], server, dry_run=False, archive=archive
    )
    assert not r["started"] and "still running" in r["skipped"][0]["why"]

    subprocess.run(["tmux", "kill-server"], capture_output=True)
    assert _wait(
        lambda: not subprocess.run(["pgrep", "-f", marker], capture_output=True).stdout
    )
    r = start(
        load_inventory(archive), "t2r", [], server, dry_run=False, archive=archive
    )
    assert [s["command"].endswith(marker) for s in r["started"]] == [True]
    assert _wait(
        lambda: bool(
            subprocess.run(["pgrep", "-f", marker], capture_output=True).stdout
        )
    )
    subprocess.run(["pkill", "-f", marker], capture_output=True)

    # an existing Rex session of the same name is never overwritten
    with pytest.raises(RuntimeError, match="already has"):
        build(archive, load_inventory(archive), ["t2r"], False, server, None)
