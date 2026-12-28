"""The words of each command a script runs, with every expansion marked.

This finds the program word of ordinary commands. It is not a Bash parser: text
inside `${...}`, arithmetic and array elements is skipped, and a script given to
another shell on stdin is not read.
"""
from __future__ import annotations

import re

from command_utils import _end_of_heredoc_body, _heredoc_delimiter
from shell_payloads import _evaluator_payload, _launched_commands
from shell_scan import _end_of_backtick, _end_of_balanced, _end_of_single_quote

VARIABLE = "\x00"      # $name, ${name}, $((sum))
SUBSTITUTION = "\x01"  # $(command), `command`
ARGUMENTS = "\x02"     # $@ and $*: the caller wrote the command out

_NAME = re.compile(r"\$(?:[A-Za-z_]\w*|[0-9@*#?$!-])")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(?:\[.*\])?\+?=", re.DOTALL)
_FUNCTION_PARENS = re.compile(r"\(\s*\)")
_LEADING = {"if", "then", "elif", "else", "while", "until", "do", "!", "{",
            "coproc"}


class _Scanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.commands: list[list[str]] = []

    def expansion(self, index: int) -> tuple[str, int]:
        """The marker for the `$` or backtick at `index`, and where it ends."""
        text = self.text
        if text[index] == "`":
            end = _end_of_backtick(text, index) or len(text) + 1
            inner = re.sub(r"\\([\\`$])", r"\1", text[index + 1:end - 1])
            self.commands += commands_run(inner)
            return SUBSTITUTION, end
        if text.startswith("$((", index):
            end = _end_of_balanced(text, index + 1, "(")
            if end and text[end - 2:end] == "))":
                return VARIABLE, end
        if text.startswith("$(", index):
            return SUBSTITUTION, self.scan(index + 2, ")")
        if text.startswith(("${", "$["), index):
            end = _end_of_balanced(text, index + 1, text[index + 1]) or len(text)
            body = text[index + 2:end - 1]
            return ARGUMENTS if body in ("@", "*") else VARIABLE, end
        name = _NAME.match(text, index)
        if not name:
            return "$", index + 1
        return ARGUMENTS if name[0] in ("$@", "$*") else VARIABLE, name.end()

    def double_quoted(self, index: int) -> tuple[str, int]:
        """The text of the double-quoted span whose body starts at `index`."""
        text = self.text
        parts = []
        while index < len(text) and text[index] != '"':
            if text[index] == "\\":
                kept = text[index + 1:index + 2]
                parts.append(kept if kept in '$`"\\' else "\\" + kept)
                index += 2
            elif text[index] in "$`":
                part, index = self.expansion(index)
                parts.append(part)
            else:
                parts.append(text[index])
                index += 1
        return "".join(parts), index + 1

    def scan(self, index: int = 0, closer: str = "") -> int:
        """Read commands up to `closer`; return the index after it."""
        text = self.text
        words: list[str] = []
        word: str | None = None
        redirected = False  # the next word is a redirection's target
        heredocs: list[tuple[str, bool, bool, int]] = []
        cases = 0
        pattern = False  # inside a `case` pattern, up to its `)`

        def end_word() -> None:
            nonlocal word, redirected, cases, pattern
            if word is None:
                return
            if redirected:
                redirected = False
            elif pattern and word == "esac":
                pattern, cases = False, cases - 1
            elif words == ["function"]:
                words.clear()  # `function name {`: the body follows
            elif words or word not in _LEADING:
                words.append(word)
                if len(words) == 3 and words[0] == "case" and word == "in":
                    words.clear()
                    pattern, cases = True, cases + 1
            word = None

        def end_command() -> None:
            nonlocal cases
            end_word()
            if words == ["esac"]:
                cases -= 1
            elif words and not pattern:
                self.commands.append(words[:])
            words.clear()

        while index < len(text):
            character = text[index]
            testing = words[:1] == ["[["] and "]]" not in (words[-1], word)
            if text.startswith("\\\n", index):
                index += 2
            elif character == "\\":
                word = (word or "") + text[index + 1:index + 2]
                index += 2
            elif character == "'" or text.startswith("$'", index):
                start = index + (character == "$")
                end = _end_of_single_quote(text, start, escapes=start > index)
                end = len(text) if end is None else end
                word = (word or "") + text[start + 1:end]
                index = end + 1
            elif character == '"' or text.startswith('$"', index):
                part, index = self.double_quoted(
                    index + 1 + (character == "$"))
                word = (word or "") + part
            elif character in "$`":
                part, index = self.expansion(index)
                word = (word or "") + part
            elif character == "#" and word is None:
                end = text.find("\n", index)
                index = len(text) if end < 0 else end
            elif character in " \t\r" or (testing and character in "\n&|()<>"):
                end_word()
                index += 1
            elif character == "\n":
                end_command()
                index += 1
                for delimiter, quoted, strip_tabs, _ in heredocs:
                    body = _end_of_heredoc_body(
                        text, index, delimiter, strip_tabs, not quoted)
                    index = body[1] if body else len(text)
                heredocs = []
            elif text.startswith(("<(", ">("), index):
                word = (word or "") + VARIABLE
                index = self.scan(index + 2, ")")
            elif character in "<>" or text.startswith("&>", index):
                if word is not None and word.isdigit():
                    word = None  # a descriptor, as in 2>file
                end_word()
                if (text.startswith("<<", index)
                        and not text.startswith("<<<", index)):
                    heredoc = _heredoc_delimiter(text, index)
                    if isinstance(heredoc, tuple):
                        heredocs.append(heredoc)
                        index = heredoc[3]
                        continue
                while index < len(text) and text[index] in "<>&|":
                    index += 1
                redirected = True
            elif character == "(":
                function = _FUNCTION_PARENS.match(text, index)
                if word is not None and _ASSIGNMENT.fullmatch(word):
                    index = _end_of_balanced(text, index, "(") or len(text)
                elif (text.startswith("((", index) and word is None
                        and words in ([], ["for"])):
                    index = _end_of_balanced(text, index, "(") or len(text)
                elif pattern:
                    index += 1
                elif function:
                    word = None
                    words.clear()
                    index = function.end()
                else:
                    end_command()
                    index = self.scan(index + 1, ")")
            elif pattern and character in ")|":
                word = None
                words.clear()
                pattern = character == "|"
                index += 1
            elif character == ")":
                end_command()
                index += 1
                if closer:
                    return index
            elif character in ";&|":
                end_command()
                pattern = cases > 0 and text.startswith((";;", ";&"), index)
                index += 1
                while index < len(text) and text[index] in ";&|":
                    index += 1
            else:
                word = (word or "") + character
                index += 1
        end_command()
        return index


def commands_run(script: str) -> list[list[str]]:
    """The words of every command in `script`, nested ones included."""
    scanner = _Scanner(script)
    scanner.scan()
    return scanner.commands


def programs_run(script: str) -> list[list[str]]:
    """As commands_run(), past wrappers and into `bash -c` and `eval` text."""
    found = []
    for words in commands_run(script):
        for command in _launched_commands(list(words)):
            found.append(command)
            payload = _evaluator_payload(command)
            # `eval "$(ssh-agent)"` runs what a named program printed.
            if payload and payload.strip() != SUBSTITUTION:
                found += programs_run(payload)
    return found
