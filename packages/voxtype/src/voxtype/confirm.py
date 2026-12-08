"""Hands-free: ask before typing a large amount of held text.

Leave voxtype listening while the TV is on and it holds whatever it
hears; the next "send it" would type all of it. So a release of more
than ``held_max_words`` words is not typed at once: a prompt above the
ghost waits, with no time limit, for one of three keys:

- Enter types everything (and presses Enter if a submit released it);
- L types only the last piece, usually what you just said;
- Esc types nothing.

Whatever is not typed goes to ``dropped.txt`` (see held.py). The keys
are taken from other apps only while the prompt is up.

Split out of app.py; ``VoiceTypeApp`` inherits these methods.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .app import VoiceTypeApp

#: The keys the prompt answers to, and what each one types.
CONFIRM_KEYS = {"enter": "all", "l": "last", "esc": "none"}


@dataclass
class Asking:
    """A release waiting for the user's answer."""

    pieces: list[str]
    session: list[str]
    enter: bool
    note: str


def prompt_text(n_words: int, enter: bool) -> str:
    """The prompt shown above the ghost (two lines at most)."""
    verb = "send" if enter else "type"
    return (
        f"{n_words:,} words held. Enter: {verb} all · "
        f"L: only your last part · Esc: none"
    )


class ConfirmMixin:
    """The large-release prompt for ``VoiceTypeApp`` (see app.py)."""

    _asking: Asking | None = None

    def _ask_or_release(
        self: VoiceTypeApp,
        pieces: list[str],
        session: list[str],
        enter: bool,
    ) -> list[str]:
        """The pieces to type now, or [] while the prompt asks.

        Over ``held_max_words`` words the prompt goes up instead. A
        release that arrives while it is up joins the text it asks
        about, and the prompt then counts both.
        """
        cap = self.cfg.held_max_words
        with self._lock:
            old = self._asking
            if old is not None:
                pieces = [*old.pieces, *pieces]
                enter = enter or old.enter
            n_words = len(" ".join(pieces).split())
            if old is None and not 0 < cap < n_words:
                return pieces
            note = prompt_text(n_words, enter)
            self._asking = Asking(pieces, session, enter, note)
        self._status(
            f"{n_words:,} words held: waiting for Enter (type all), "
            "L (only the last part) or Esc (none)"
        )
        return []

    def _is_asking(self: VoiceTypeApp) -> bool:
        """Whether the prompt is up (its keys are taken only then)."""
        with self._lock:
            return self._asking is not None

    def _answer(self: VoiceTypeApp, choice: str) -> None:
        """Key handler: type "all", the "last" piece, or "none"."""
        with self._lock:
            ask, self._asking = self._asking, None
            version = self._state_version
        if ask is None:
            return
        pieces, session = ask.pieces, ask.session
        if choice == "all":
            keep, rest = pieces, []
        elif choice == "last":
            keep, rest = pieces[-1:], pieces[:-1]
        else:
            keep, rest = [], pieces
        self._status(
            {"all": "typing all of it", "last": "typing only the last part",
             "none": "typing none of it"}[choice]
        )

        def act(v: int | None, at: float) -> None:
            self._clear_note()
            if rest:
                self._hold_over_cap(" ".join(rest), session, bool(keep))
            self._send_held(
                keep, v, at, session, ask.enter and bool(keep), asked=True
            )

        self._deliver(version, act)

    def _answer_keys(self: VoiceTypeApp) -> list[tuple]:
        """Hotkey bindings for the prompt: (key, handler, when)."""
        c = self.cfg
        if c.mode != "vad" or not c.wait_for_submit or c.held_max_words <= 0:
            return []
        return [
            (key, lambda choice=choice: self._answer(choice), self._is_asking)
            for key, choice in CONFIRM_KEYS.items()
        ]
