"""Tell apart Codex panes that share a background server and a folder.

A Codex TUI attached to a shared app-server holds no rollout of its own, and
its hooks run in the server, so nothing on disk says which thread a pane
shows. The pane itself does: Codex sets the terminal title to
``<thread name> | <folder>``, and the screen shows the thread's messages.
``by_title`` reads the first; ``text_scores`` matches the second against
each candidate thread's messages in its rollout.
"""

from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path

TITLE_SEP = " | "
ELLIPSIS = ("...", "…")
MIN_LINE = 24  # shorter screen lines are too common to tell threads apart
MIN_SCORE = 3  # screen lines a thread must contain to be the pane's
# Only the bottom of a pane counts: older scrollback may be another thread
# the pane showed before.
SCREEN_LINES = 60
# Inline markup the TUI draws as styling: dropped with no space left behind,
# so "**billing**." reads "billing." as on screen. Rules and table bars
# separate words, so they become spaces.
_MARKUP = re.compile(r"[*`#>]+")
_BARS = re.compile(r"[│┃|]+")
_LEAD = re.compile(r"^[\s•›▸◦·\-–—]+")
_SPACE = re.compile(r"\s+")


def title_name(title: str | None) -> tuple[str, bool] | None:
    """The thread name in a Codex title, and whether it was cut short.

    Args:
        title: The pane's title, such as ``autocon-repo | farchat``.

    Returns:
        ``(name, truncated)``, or None if the title names no thread.
    """
    if not title or TITLE_SEP not in title:
        return None
    # The folder comes last and has no separator; a thread name may.
    name = title.rsplit(TITLE_SEP, 1)[0].strip()
    for mark in ELLIPSIS:
        if name.endswith(mark):
            name = name[: -len(mark)].rstrip()
            return (name, True) if name else None
    return (name, False) if name else None


def by_title(title: str | None, threads: list[dict]) -> list[dict]:
    """The threads whose name is the one in the pane's title.

    Args:
        title: The pane's title.
        threads: Candidate threads (``rollout_info`` records).

    Returns:
        The matching threads; more than one means the title cannot decide.
    """
    found = title_name(title)
    if found is None:
        return []
    name, cut = found
    return [
        t
        for t in threads
        if t.get("name")
        and (t["name"].startswith(name) if cut else t["name"] == name)
    ]


def title_allows(title: str | None, thread: dict) -> bool:
    """False if the title names a thread and ``thread`` has another name.

    A thread without a known name is not ruled out: the title may simply
    show the name Codex has not written to its index yet.
    """
    found = title_name(title)
    if found is None or not thread.get("name"):
        return True
    return bool(by_title(title, [thread]))


def norm(text: str) -> str:
    """Text as both the screen and a rollout show it: no markup, bullets,
    case or repeated spaces."""
    text = _BARS.sub(" ", _MARKUP.sub("", _LEAD.sub("", text)))
    return _SPACE.sub(" ", text).strip().lower()


def rollout_text(path: str | Path) -> str:
    """The user and assistant messages of a whole rollout, normalized and
    joined with spaces (lines wrap differently on screen).

    The whole file is read, however much tool output follows the messages
    on screen; results are cached while the file is unchanged.
    """
    try:
        st = os.stat(path)
    except OSError:
        return ""
    return _rollout_text(str(path), st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=256)
def _rollout_text(path: str, mtime_ns: int, size: int) -> str:
    parts = []
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                if b'"message"' in raw:
                    parts += _messages(raw.decode("utf-8", "replace"))
    except OSError:
        return ""
    return " ".join(parts)


def _messages(line: str) -> list[str]:
    """The normalized user and assistant texts of one rollout line."""
    try:
        rec = json.loads(line)
    except ValueError:
        return []  # a line still being written
    p = rec.get("payload") or {}
    if rec.get("type") != "response_item" or p.get("type") != "message":
        return []
    if p.get("role") not in ("user", "assistant"):
        return []
    return [
        norm(c["text"])
        for c in p.get("content") or []
        if isinstance(c, dict) and isinstance(c.get("text"), str)
    ]


def screen_lines(lines: list[str]) -> set[str]:
    """The pane lines long enough to tell threads apart, normalized."""
    return {x for x in map(norm, lines) if len(x) >= MIN_LINE}


def text_scores(lines: list[str], threads: list[dict]) -> dict[str, int]:
    """How many of the pane's screen lines each thread's messages contain.

    Args:
        lines: The pane's text; only its last ``SCREEN_LINES`` count.
        threads: Candidate threads, each with ``session_id`` and ``rollout``.

    Returns:
        Session id -> number of screen lines found in that thread.
    """
    want = screen_lines(lines[-SCREEN_LINES:])
    scores = {}
    for t in threads:
        text = rollout_text(t["rollout"]) if want and t.get("rollout") else ""
        scores[t["session_id"]] = sum(1 for x in want if x in text)
    return scores


def best_by_text(lines: list[str], threads: list[dict]) -> tuple[dict, int] | None:
    """The one thread the screen clearly shows, with its score.

    Clearly means at least ``MIN_SCORE`` lines and at least twice as many as
    any other thread, so two threads on the same work do not get mixed up.
    """
    scores = text_scores(lines, threads)
    ranked = sorted(threads, key=lambda t: scores[t["session_id"]], reverse=True)
    if not ranked:
        return None
    top = scores[ranked[0]["session_id"]]
    second = scores[ranked[1]["session_id"]] if len(ranked) > 1 else 0
    if top >= MIN_SCORE and top >= 2 * second:
        return ranked[0], top
    return None
