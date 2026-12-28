"""The git guards see a git command behind a wrapper."""
import io
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bash_hook
import git_commit_block_hook

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bash_hook.py")


def decide(command, cwd=None):
    event = {"tool_name": "Bash", "tool_input": {"command": command}}
    result = subprocess.run([sys.executable, HOOK], input=json.dumps(event), cwd=cwd,
                            capture_output=True, text=True, check=True)
    return result.stdout


@pytest.mark.parametrize("command", [
    "command git add -A", "time git add -A", "sudo git add -A",
    "bash -c 'git add -A'", "bash -c 'cd x && command git add -A'",
    "nohup git reset --hard", "time git checkout -f",
])
def test_wrapped_git_command_is_blocked(command):
    assert "deny" in decide(command) or "block" in decide(command)


@pytest.mark.parametrize("command", [
    "time git status", "command git log -3", "bash -c 'git diff'",
    "command -v git",
])
def test_harmless_wrapped_command_is_allowed(command):
    assert "deny" not in decide(command) and "block" not in decide(command)


@pytest.fixture
def repo(tmp_path):
    def git(*arguments):
        subprocess.run(["git", "-C", tmp_path, "-c", "user.name=t", "-c",
                        "user.email=t@example.com", *arguments],
                       check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "lost.txt").write_text("x")
    git("add", "sub/lost.txt")
    git("commit", "-qm", "x")
    return tmp_path


def test_assignment_keeps_the_restore_of_a_missing_file(repo):
    (repo / "sub" / "lost.txt").unlink()
    assert "deny" not in decide("git restore lost.txt", repo / "sub")
    assert "deny" not in decide("FOO=1 git restore lost.txt", repo / "sub")


@pytest.mark.parametrize("env", ["env", "/usr/bin/env"])
def test_env_directory_is_kept(repo, env):
    command = f"{env} -C {repo} git add {repo}/sub"
    assert "deny" not in decide(command, repo / "sub")


def test_document_in_a_payload_is_not_checked():
    assert "deny" not in decide("bash -c 'cat <<\"EOF\"\ngit add -A\nEOF'")


@pytest.mark.parametrize("prefix", ["A=1", "time"])
def test_session_permission_reaches_the_wrapped_commit(
        monkeypatch, capsys, tmp_path, prefix):
    monkeypatch.delenv("CCTOOLS_ALLOW_GIT", raising=False)
    monkeypatch.setattr(git_commit_block_hook, "FLAG_DIR", str(tmp_path))
    (tmp_path / "allow-git-commit.s1").touch()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "tool_name": "Bash", "session_id": "s1",
        "tool_input": {"command": f"{prefix} git commit -m x"}})))
    with pytest.raises(SystemExit):
        bash_hook.main()
    assert "approve" in capsys.readouterr().out
