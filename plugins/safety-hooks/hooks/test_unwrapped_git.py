"""The git guards see a git command behind a wrapper."""
import json
import os
import subprocess
import sys

import pytest

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bash_hook.py")


def decide(command):
    event = {"tool_name": "Bash", "tool_input": {"command": command}}
    result = subprocess.run([sys.executable, HOOK], input=json.dumps(event),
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
