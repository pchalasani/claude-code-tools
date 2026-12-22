"""Hands-free: ask before typing a large amount of held text.

Leave voxtype listening while the TV is on and it holds whatever it
hears; the next "send it" would type all of it. So a release of more
than ``held_max_words`` words is not typed at once: a prompt above the
ghost waits, with no time limit, for one of three keys:

- Enter types everything (and presses Enter if a submit released it);
- L types only the last part: what was said since the last silence of
  more than 15 s, usually what you just said (redecode.last_part);
- Esc types nothing.

Whatever is not typed goes to ``dropped.txt`` (see held.py). The keys
are taken from other apps only while the prompt is up.

Split out of app.py; ``VoiceTypeApp`` inherits these methods.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .redecode import last_part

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
    #: The key's choice once answered; the answer is applied in turn on
    #: the delivery queue, and until then the text it asks about grows.
    answered: str = ""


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
    ) -> list[str] | None:
        """The pieces to type now, or None while the prompt asks.

        Over ``held_max_words`` words the prompt goes up instead. A
        release that arrives while it is up joins the text it asks
        about, and the prompt then counts both.
        """
        cap = self.cfg.held_max_words
        with self._lock:
            old = self._asking
            if old is not None:
                old.pieces.extend(pieces)
                old.enter = old.enter or enter
                if not old.answered:
                    n = len(" ".join(old.pieces).split())
                    old.note = prompt_text(n, old.enter)
                return None
            n_words = len(" ".join(pieces).split())
            if not 0 < cap < n_words:
                return pieces
            note = prompt_text(n_words, enter)
            self._asking = Asking(pieces, session, enter, note)
        self._status(
            f"{n_words:,} words held: waiting for Enter (type all), "
            "L (only the last part) or Esc (none)"
        )
        return None

    def _join_if_asking(self: VoiceTypeApp, text: str, enter: bool) -> bool:
        """Add ``text`` (and its Enter) to the prompt's text, if it is up.

        Speech still being decoded when the prompt went up (a pause, say)
        must not be typed, or Enter pressed, ahead of the text it asks
        about. Returns whether it was added.
        """
        with self._lock:
            ask = self._asking
            if ask is None:
                return False
            if text:
                ask.pieces.append(text)
            ask.enter = ask.enter or enter
            if not ask.answered:
                n_words = len(" ".join(ask.pieces).split())
                ask.note = prompt_text(n_words, ask.enter)
        self._status(f'added to the prompt: "{text}"' if text else
                     "Enter added to the prompt")
        return True

    def _is_asking(self: VoiceTypeApp) -> bool:
        """Whether the prompt is up (its keys are taken only then)."""
        with self._lock:
            return self._asking is not None and not self._asking.answered

    def _answer(self: VoiceTypeApp, choice: str) -> None:
        """Key handler: type "all", the "last" piece, or "none".

        The prompt is cleared only when the answer's turn comes on the
        delivery queue: a release queued before it (under LLM cleanup)
        still joins the prompt's text instead of being typed first.
        """
        said = {"all": "typing all of it", "last": "typing only the last part",
                "none": "typing none of it"}[choice]
        with self._order_lock:  # in turn with utterances (see app.py)
            with self._lock:
                ask = self._asking
                if ask is None or ask.answered:
                    return
                ask.answered, ask.note = choice, said[0].upper() + said[1:]
                version = self._state_version
            self._status(said)
            # Queued: typing may decode the message again (redecode.py),
            # which must not run here, holding up the capture thread.
            self._deliver(
                version, lambda v, at: self._apply_answer(ask, v, at),
                queued=True,
            )

    def _apply_answer(
        self: VoiceTypeApp, ask: Asking, v: int | None, at: float
    ) -> None:
        """Type the part of ``ask`` its answer keeps (delivery thread)."""
        with self._lock:
            if self._asking is ask:
                self._asking = None
            pieces, session = list(ask.pieces), ask.session
            choice, enter = ask.answered, ask.enter
        if choice == "all":
            keep, rest = pieces, []
        elif choice == "last":
            i = last_part(pieces, self.cfg.held_max_words)
            keep, rest = pieces[i:], pieces[:i]
        else:
            keep, rest = [], pieces
        self._clear_note()
        if rest:
            self._hold_over_cap(" ".join(rest), session, bool(keep))
        self._send_held(
            keep, v, at, session, enter and bool(keep), asked=choice
        )

    def _answer_keys(self: VoiceTypeApp) -> list[tuple]:
        """Hotkey bindings for the prompt: (key, handler, when)."""
        c = self.cfg
        if c.mode != "vad" or not c.wait_for_submit or c.held_max_words <= 0:
            return []
        return [
            (key, lambda choice=choice: self._answer(choice), self._is_asking)
            for key, choice in CONFIRM_KEYS.items()
        ]
