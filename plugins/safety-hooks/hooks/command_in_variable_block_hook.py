"""
Refuse a command whose program name is not in its text.

The other guards match the command text, and the shell expands variables
afterwards. In `tool=/bin/rm; "$tool" -rf x` none of them sees rm. Only the
program's own name has to be literal: `"$bin_dir/tool"` is allowed, and so are
variables in arguments and `"$@"`, whose command the caller wrote out.
"""
from __future__ import annotations

import re

from program_words import SUBSTITUTION, VARIABLE, programs_run

_HIDDEN_NAME = re.compile(rf"(?:.*/)?[{VARIABLE}{SUBSTITUTION}]+", re.DOTALL)


def check_command_in_variable_command(command: str) -> tuple[bool, str | None]:
    """
    Check whether any command runs a program named by an expansion.

    Returns tuple: (should_block: bool, reason: str or None)
    """
    try:
        programs = programs_run(command)
    except RecursionError:
        return True, "This command is nested too deeply to check. Simplify it."
    hidden = next((words for words in programs
                   if _HIDDEN_NAME.fullmatch(words[0])), None)
    if hidden is None:
        return False, None
    shown = " ".join(hidden)[:120]
    shown = shown.replace(VARIABLE, "$...").replace(SUBSTITUTION, "$(...)")
    return True, f"""BLOCKED: the program's name is not in the command text.

Found: `{shown}`

The user requires every program name to be visible, so that approval checks and
shell history can see what ran. This refusal is the user's decision.

- If only the spelling is the problem, write the program's name or its absolute
  path literally and run it again: `/usr/local/bin/tool apply`, not
  `"$tool" apply`. Repeating a long name or `git -C <dir>` is fine. In a loop
  over programs, write one command for each.
- Use the name its vendor gave it. A variable only renames a command. If a
  different command is needed, ask the user about writing one with its own name.
- If the literal command is refused too, stop and tell the user. Do not reach
  the same effect through a function, an alias, a script file, another language
  or another tool."""
