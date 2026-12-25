"""Hands-free: the word cap, the long-silence note, notes, release keys.

Split out of app.py to keep it readable; ``VoiceTypeApp`` inherits these
methods, and they use its state (``_lock``, ``_session_texts``, ``cfg``,
...). Notes are short messages, up to two lines, shown by the ghost (see overlay.py).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from .config import DEFAULT_CONFIG_PATH
from .logic import (
    collapse_repeats,
    is_any_phrase,
    strip_fillers,
    strip_submit_suffix,
)
from .mode_menu import chord_label
from .postprocess import soften_swearing

if TYPE_CHECKING:
    from .app import VoiceTypeApp

#: How long a note stays under the ghost, unless cleared sooner.
NOTE_SECONDS = 30.0

#: Past this many times ``held_max_words``, text set aside by the cap is
#: only saved to a file: the paste-again hotkey would flood the app.
PASTE_MAX_CAPS = 2


class HeldNotesMixin:
    """Word cap and notes for ``VoiceTypeApp`` (see app.py)."""

    def _hold_over_cap(
        self: VoiceTypeApp, text: str, session: list[str], more: bool
    ) -> None:
        """Keep over-cap ``text`` out of the app, but rescuable.

        It is saved to ``dropped.txt``. Unless it is far over the cap,
        it also starts the paste-again hotkey's message; ``more`` means
        the rest of that message is about to be typed.
        """
        n_words = len(text.split())
        if self.cfg.strip_fillers:
            text = collapse_repeats(strip_fillers(text))
        if self.cfg.soften_swearing:  # it can be pasted again later
            text = soften_swearing(text)
        cap = self.cfg.held_max_words
        with self._lock:
            # A pause and resume since it arrived started a new session:
            # then the paste-again hotkey cannot reach it.
            current = session is self._session_texts
            pasteable = current and n_words <= PASTE_MAX_CAPS * cap
            if current:
                self._msg_start = len(session)
                self._sent = not more
            session.append(text)
            if current and not pasteable:
                self._msg_start = len(session)
        where = self._save_unsent(text, f"{n_words} words, not typed")
        self._status(f"{n_words} held words not typed{where}")
        did = "Typed only your last part" if more else "Nothing typed"
        rest = "The rest is" if more else "It is"
        self._show_note(
            f"{did}." + (f"\n{rest} saved in dropped.txt." if where else "")
        )

    def _join_split_phrase(self: VoiceTypeApp, text: str) -> str:
        """``text``, joined to the last held piece when only the two
        together are a submit or show phrase ("Okay." then "show me");
        that piece is then no longer held."""
        c = self.cfg
        ps = [*c.submit_phrases, *c.submit_suffixes, *c.show_suffixes]
        with self._lock:
            last = self._held[-1] if self._held else ""
        if not last or is_any_phrase(text, ps):
            return text
        if not is_any_phrase(f"{last} {text}", ps):
            return text
        with self._lock:
            if self._held and self._held[-1] == last:
                self._held.pop()
                return f"{last} {text}"
        return text

    def _note_kept(self: VoiceTypeApp, n_words: int, gap: float) -> None:
        """Say that words held from before a long silence are kept."""
        self._status(
            f"still holding {n_words} words from before a "
            f"{gap:.0f}s silence"
        )
        key = self.cfg.discard_hotkey
        self._show_note(
            f"Keeping {n_words} words from {gap / 60:.0f} min ago."
            + (
                f"\n{chord_label(key)} drops them, or they go with your "
                "message."
                if key
                else ""
            )
        )

    def _split_suffix(self, text: str) -> tuple[str, bool, bool]:
        """Split off a trailing submit ("send it") or show ("ok show") phrase.

        Returns the text to type, whether to press Enter after it, and
        whether a show phrase ended it (type held text, no Enter).
        """
        for phrases, enter in (
            (self.cfg.submit_suffixes, True), (self.cfg.show_suffixes, False)
        ):
            rest = strip_submit_suffix(text, phrases)
            if rest is not None:
                said = text[len(rest):].strip(" \t\n,;:-–—")
                kind = "submit" if enter else "show"
                self._status(f'{kind} phrase: "{said}"')
                return rest, enter, not enter
        return text, False, False

    @staticmethod
    def _save_unsent(text: str, why: str) -> str:
        """Append ``text`` to ``dropped.txt`` next to the default config.

        Returns:
            "; saved to <path>" for the status line, or "" on failure.
        """
        path = DEFAULT_CONFIG_PATH.parent / "dropped.txt"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"--- {stamp}: {why}\n{text}\n\n")
        except OSError:
            return ""
        return f"; saved to {path}"

    def _show_note(
        self: VoiceTypeApp, text: str, seconds: float = NOTE_SECONDS
    ) -> None:
        """Show ``text`` under the ghost for ``seconds``."""
        with self._lock:
            self._note = text
            self._note_until = time.monotonic() + seconds

    # -- keys that release the held message (pause_hotkey, show_hotkey) --

    def _keys_release(self: VoiceTypeApp) -> bool:
        """Whether the main hotkey submits (see ``Config.pause_hotkey``)."""
        c = self.cfg
        on = c.mode == "vad" and c.wait_for_submit and bool(c.pause_hotkey)
        # A pause_hotkey that failed to bind leaves the main one pausing.
        return on and getattr(self, "_pause_bound", True)

    def hotkey_pressed(self: VoiceTypeApp) -> None:
        """The main hotkey: submits while listening if ``pause_hotkey``
        is set (that key pauses then), else pauses or resumes."""
        if self._keys_release() and self._is_discardable():
            self.release_held(enter=True)
        else:
            self.toggle()

    def show_pressed(self: VoiceTypeApp) -> None:
        """The show hotkey: type what is held, without Enter."""
        self.release_held(enter=False)

    def release_held(self: VoiceTypeApp, enter: bool) -> None:
        """Type what is held, then press Enter if ``enter``.

        The engine first finishes the words being said, so they go with
        the message; engines that cannot do that release at once.
        """
        if not self._ready.is_set():
            self._status("still starting up — wait for the 'ready' message")
            return
        if not self._is_discardable():
            return
        now = time.monotonic()
        with self._lock:
            # A chord fired twice (key repeat, macro keyboards) is one press.
            if now - getattr(self, "_last_release", 0.0) < self.TOGGLE_DEBOUNCE:
                return
            self._last_release = now
            version, held = self._state_version, self._held

        def release() -> None:
            with self._order_lock:
                with self._lock:
                    # A new list: the words in flight ended with a submit
                    # or show phrase, or it was discarded or paused. Only
                    # a show key pressed just before still lets a submit
                    # through (the later key wins).
                    shown = enter and self._held is getattr(
                        self, "_key_shown", None
                    )
                    if self._held is not held and not shown:
                        return
                    if not enter and not self._held:
                        return  # nothing to show
                    words = len(" ".join(self._held).split())
                    asking = self._asking is not None
                if not self._hold_text(version, "", enter, not enter):
                    return
                with self._lock:
                    self._key_shown = None if enter else self._held
            self._status("submit hotkey" if enter else "show hotkey")
            cap = self.cfg.held_max_words
            if asking or 0 < cap < words:
                return  # the large-paste prompt asks first, with its note
            note = "Sent." if enter else "Typed. Press Enter to send."
            self._deliver(None, lambda v, at: self._show_note(note, 3.0))

        then = getattr(self._engine, "request_flush_then", None)
        if then is None:
            release()
        else:
            then(release)

    def _clear_note(self: VoiceTypeApp) -> None:
        """Hide the note: what it was about has been sent or dropped."""
        with self._lock:
            self._note, self._note_until = "", 0.0

    def current_note(self: VoiceTypeApp) -> str:
        """The note to show under the ghost now, or ""."""
        with self._lock:
            if self._asking is not None:
                return self._asking.note
            if time.monotonic() < self._note_until:
                return self._note
            return ""
