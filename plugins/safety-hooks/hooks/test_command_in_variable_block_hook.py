"""Tests for refusing a command whose program name is not in its text."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from command_in_variable_block_hook import check_command_in_variable_command

REFUSED = [
    'tool=/opt/bin/tool; "$tool" send', "$tool send", "${tool} send",
    "/bin/$tool x", "$(which tool) apply", "`which tool` apply",
    "sudo $tool x", "env -C /tmp A=1 $tool x", "xargs $tool < list",
    "true && $tool x", "if $tool x; then :; fi", "f() { $tool x; }; f",
    "function f { $tool x; }", "for t in a b; do $t --version; done",
    "case a in a) $tool x;; esac", 'echo "$($tool x)"', "( $tool x )",
    "bash -c '$tool x'", 'bash -c "$tool x"', 'eval "$command"',
    "find . -exec $tool {} ;", ">out $tool x", "2>&1 $tool x",
    "[[ -n $x ]] && $tool x", "cat <<'EOF'\ntext\nEOF\n$tool x",
    'cmd=(git status); "${cmd[@]}"', "A[0]=1 $tool x", "cat <($tool x)",
]
ALLOWED = [
    '"$bin_dir/tool" x', "echo $tool", "tool=/bin/rm", "a=($x $y)",
    "a+=($x)", "A[0]=$x", 'retry() { "$@"; }; retry curl x', "echo '$tool x'",
    'eval "$(ssh-agent)"', "[[ -n $x && $y == z ]]", "[[ $a =~ ^(x|y)$ ]]",
    "(( $x + 1 ))", "for (( i=0; $i < 3; i++ )); do echo x; done",
    "case $x in $y) echo a;; $z|b) echo c;; esac", "echo x # ; $tool",
    "cat <<'EOF'\n$tool x\nEOF", "cat <<EOF\n$tool x\nEOF",
    "git commit -m \"$(cat <<'EOF'\n$tool x; it's\nEOF\n)\"",
    'grep -q x <<< "$data" && bash script.sh', "echo x > $file",
    "while read -r a; do echo; done < <(ls $x)", "command -v $tool",
    "echo x \\\n  $tool", "x=$(( $a * 2 ))", "echo ${x:-$(date)}",
]


@pytest.mark.parametrize("command", REFUSED)
def test_hidden_program_name_is_refused(command):
    blocked, reason = check_command_in_variable_command(command)
    assert blocked
    assert "user's decision" in reason


@pytest.mark.parametrize("command", ALLOWED)
def test_visible_program_name_is_allowed(command):
    assert check_command_in_variable_command(command) == (False, None)


def test_deep_nesting_is_refused():
    assert check_command_in_variable_command("$(" * 5000 + ")" * 5000)[0]
