"""Hands-free: decode a held message again, whole, before typing it.

Pauses cut speech into short pieces, and the transcriber often gets a
short piece wrong or returns nothing for it: "Yeah, this is a, um" came
back as "Yeah." and "fix that will catch, um" as nothing. Decoded
together, the same audio came out right. So voxtype keeps the audio of
every recent piece, empty ones included, and when a held message is
released it decodes the audio from the first held piece up to the last
one in one pass, and types that, followed by the last piece as heard.
The last piece is left out because it usually ends with the submit
phrase, which was already taken off its text.

A held piece is a ``Piece``: its text, plus the number of the audio
segment it came from (see ``SegmentLog``) and of the segment its
message started at. Only pieces of one message are decoded together:
a discard, or a second message joining the large-paste prompt, starts
a new message, whose audio must not bring back the earlier one's.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Callable

import numpy as np

from .rejoin import join_audio

Transcribe = Callable[[np.ndarray, int], str]

#: Audio kept for decoding again: enough for a long held message.
KEEP_SECONDS = 300.0
#: Longer stretches are typed as heard: decoding them would hold up typing.
MAX_SECONDS = 120.0
#: Audio is decoded again in groups of whole segments up to this long.
#: The transcriber is shared with the capture thread, which cannot read
#: the microphone while it waits (its buffer holds about half a second),
#: so no single decode may take long: ~20 s decodes in ~0.5 s.
GROUP_SECONDS = 20.0
#: The whole decode is used only if it keeps at least this share of the
#: words heard piece by piece; less means it went wrong.
MIN_WORD_SHARE = 0.6


class Piece(str):
    """Held text that remembers the audio segment it came from."""

    seq: int
    first: int

    def __new__(cls, text: str, seq: int, first: int) -> Piece:  # noqa: D102
        obj = super().__new__(cls, text)
        obj.seq, obj.first = seq, first
        return obj


class SegmentLog:
    """The audio of recent segments, numbered in the order heard."""

    def __init__(self, keep_seconds: float = KEEP_SECONDS) -> None:
        self._keep = keep_seconds
        self._lock = threading.Lock()
        self._segments: deque[tuple[int, np.ndarray, int]] = deque()
        self.last_seq = 0

    def wrap(self, transcribe: Transcribe) -> Transcribe:
        """``transcribe``, recording each segment it is given first."""

        def recording(samples: np.ndarray, sample_rate: int) -> str:
            audio = np.asarray(samples, np.float32)
            if audio.size and np.abs(audio).max() > 0:  # not a warm-up
                self._add(audio.copy(), sample_rate)
            return transcribe(samples, sample_rate)

        return recording

    def _add(self, audio: np.ndarray, rate: int) -> None:
        with self._lock:
            self.last_seq += 1
            self._segments.append((self.last_seq, audio, rate))
            total = sum(a.size / r for _, a, r in self._segments)
            while len(self._segments) > 1 and total > self._keep:
                _, a, r = self._segments.popleft()
                total -= a.size / r

    def audio(
        self, first: int, last: int, group_seconds: float = GROUP_SECONDS
    ) -> tuple[list[np.ndarray], int] | None:
        """Segments ``first`` to ``last``, joined into groups of at most
        ``group_seconds`` (a longer segment is a group of its own), or
        None if any segment is gone."""
        with self._lock:
            found = [s for s in self._segments if first <= s[0] <= last]
        if len(found) != last - first + 1:
            return None
        rate = found[0][2]
        if any(r != rate for _, _, r in found):
            return None
        groups: list[np.ndarray] = []
        for _, audio, _ in found:
            if groups and (groups[-1].size + audio.size) / rate <= group_seconds:
                groups[-1] = join_audio(groups[-1], audio, rate)
            else:
                groups.append(audio)
        return groups, rate


def piece(text: str, engine: object, held: list[str]) -> str:
    """``text`` as a ``Piece`` of the engine's latest segment, if logged.

    ``held`` is what is held before it: its message starts at the first
    held piece, or here when nothing is held.
    """
    log = getattr(engine, "segments", None)
    seq = getattr(log, "last_seq", 0)
    if not seq:
        return text
    first = getattr(held[0], "first", 0) if held else seq
    return Piece(text, seq, first)


def _span(engine: object, pieces: list[str]) -> tuple[int, int] | None:
    """The segments to decode again for ``pieces``, or None for none."""
    seqs = [getattr(p, "seq", None) for p in pieces]
    starts = {getattr(p, "first", None) for p in pieces}
    if len(pieces) < 2 or None in seqs or len(starts) != 1:
        return None  # nothing to gain, not logged, or several messages
    if getattr(engine, "transcribe_whole", None) is None:
        return None
    first, last = starts.pop(), seqs[-1] - 1
    return (first, last) if first and last > first else None


def will_decode(engine: object, pieces: list[str]) -> bool:
    """Whether ``whole_text`` may decode: then it must not run on the
    capture thread, where it would hold up the microphone."""
    return _span(engine, pieces) is not None


def whole_text(
    engine: object,
    pieces: list[str],
    status: Callable[[str], None],
    max_words: int = 0,
) -> str | None:
    """The released ``pieces`` decoded again as one, or None to keep them.

    None when there is nothing to gain (fewer than two segments before
    the last piece), when the audio is gone or too long, when the
    decode fails or loses too many words, or when it comes to more than
    ``max_words`` (0: no limit): the large-paste prompt was not asked
    about that much text.
    """
    span = _span(engine, pieces)
    log = getattr(engine, "segments", None)
    if span is None or log is None:
        return None
    got = log.audio(*span)
    if got is None or sum(g.size for g in got[0]) / got[1] > MAX_SECONDS:
        return None
    heard = " ".join(pieces[:-1])
    try:
        decode = engine.transcribe_whole  # type: ignore[attr-defined]
        groups, rate = got
        text = " ".join(t for g in groups if (t := decode(g, rate).strip()))
    except Exception as e:  # noqa: BLE001 - typing as heard is the fallback
        status(f"decoding the message again failed: {e}")
        return None
    if len(text.split()) < MIN_WORD_SHARE * len(heard.split()):
        status(f'decoded again, but kept as heard: "{text}"')
        return None
    if max_words and len(f"{text} {pieces[-1]}".split()) > max_words:
        status(f'decoded again, but over held_max_words: "{text}"')
        return None
    if text != heard:
        status(f'decoded the message again: "{text}" (was "{heard}")')
    return f"{text} {pieces[-1]}".strip()


def serialized(transcribe: Transcribe) -> Transcribe:
    """``transcribe`` callable from two threads, one decode at a time."""
    lock = threading.Lock()

    def one_at_a_time(samples: np.ndarray, sample_rate: int) -> str:
        with lock:
            return transcribe(samples, sample_rate)

    return one_at_a_time
