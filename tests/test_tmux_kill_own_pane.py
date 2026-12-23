"""Real-tmux regression: `tmux-cli kill` refuses the pane it runs in."""

import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

Tmux = Callable[..., str]


@pytest.fixture
def tmux() -> Iterator[Tmux]:
    """Run tmux commands on a private server with two panes."""
    binary = shutil.which("tmux")
    if binary is None:
        pytest.skip("tmux is required for this integration test")
    # A socket path is limited to about 104 bytes.
    base = Path(tempfile.mkdtemp(prefix="tkop", dir="/tmp"))
    command = [binary, "-f", "/dev/null", "-S", str(base / "s")]

    def run(*args: str) -> str:
        return subprocess.run(
            [*command, *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        run("new-session", "-d", "-s", "own", "-x", "150", "-y", "40", "/bin/sh")
        run("split-window", "-d", "-t", "own", "/bin/sh")
        yield run
    finally:
        subprocess.run([*command, "kill-server"], capture_output=True, check=False)
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.parametrize("form", ["id", "padded", "signed", "index", "full"])
@pytest.mark.parametrize("own", [True, False], ids=["own", "other"])
def test_kill_refuses_only_the_callers_own_pane(
    tmux: Tmux, tmp_path: Path, form: str, own: bool
) -> None:
    """The caller is not the active pane, which must not hide that it is its own."""
    active, caller = tmux("list-panes", "-t", "own", "-F", "#{pane_id}").split()
    victim = caller if own else active
    index = tmux("display-message", "-p", "-t", victim, "#{pane_index}")
    window = tmux("display-message", "-p", "-t", victim, "#{window_index}")
    target = {
        "id": victim,
        "padded": f"%0{victim[1:]}",
        "signed": f"%+{victim[1:]}",
        "index": index,
        "full": f"own:{window}.{index}",
    }[form]
    out = tmp_path / "out"
    code = "from claude_code_tools.tmux_cli_controller import main; main()"
    command = shlex.join([sys.executable, "-c", code, "kill", f"--pane={target}"])
    log = shlex.quote(str(out))
    typed = f"{command} > {log} 2>&1; echo done $? >> {log}"
    tmux("send-keys", "-t", caller, "-l", typed)
    tmux("send-keys", "-t", caller, "Enter")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if out.exists() and "done" in out.read_text():
            break
        if caller not in tmux("list-panes", "-t", "own", "-F", "#{pane_id}").split():
            pytest.fail("the caller's own pane was killed")
        time.sleep(0.1)
    left = tmux("list-panes", "-t", "own", "-F", "#{pane_id}").split()
    if own:
        assert "Cannot kill own pane" in out.read_text()
        assert "done 1" in out.read_text()
        assert left == [active, caller]
    else:
        assert "Pane killed" in out.read_text()
        assert "done 0" in out.read_text()
        assert left == [caller]
