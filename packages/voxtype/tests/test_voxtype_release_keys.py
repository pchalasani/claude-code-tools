"""Hands-free release keys: the main hotkey submits, show_hotkey types.

With ``pause_hotkey`` set, the main hotkey no longer pauses hands-free
listening: it types what is held and presses Enter. ``show_hotkey``
types it without Enter. The words still being said go with it.
"""

from __future__ import annotations

import pytest

from voxtype.config import Config
from voxtype.config_sample import sample_config


class OrderedTypist:
    """Typist stand-in that records typing and Enter in one ordered log."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def type_text(self, text: str) -> None:
        self.events.append(text)

    def press_enter(self) -> None:
        self.events.append("<ENTER>")


class FlushingEngine:
    """Engine stand-in: on a flush it delivers the words in flight."""

    def __init__(self) -> None:
        self.app = None
        self.in_flight: list[str] = []
        self.resets = 0

    def request_flush_then(self, done) -> None:  # noqa: ANN001
        for text in self.in_flight:
            self.app.handle_utterance(text)
        self.in_flight = []
        done()

    def request_reset(self) -> None:
        self.resets += 1


@pytest.fixture
def make_app(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Build a hands-free VoiceTypeApp that records keystrokes."""
    import voxtype.app as app_mod

    def make(engine=None, **kw):  # noqa: ANN001, ANN003, ANN202
        kw.setdefault("mode", "vad")
        kw.setdefault("sounds", False)
        kw.setdefault("overlay", False)
        kw.setdefault("copy_to_clipboard", False)
        kw.setdefault("strip_fillers", False)
        kw.setdefault("pause_hotkey", "<ctrl>+<shift>+;")
        kw.setdefault("show_hotkey", "<ctrl>+.")
        cfg = Config(**kw)
        cfg.validate()
        monkeypatch.setattr(app_mod, "Typist", OrderedTypist)
        app = app_mod.VoiceTypeApp(cfg)
        if engine is not None:
            engine.app = app
            app._engine = engine
        return app

    return make


def test_hotkey_submits_and_keeps_listening(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.handle_utterance("First the office.")
    app.handle_utterance("Then home.")
    app.hotkey_pressed()
    assert app.typist.events == ["First the office. Then home. ", "<ENTER>"]
    assert app._state.name == "ACTIVE"
    assert app.current_note() == "Sent."


def test_words_in_flight_go_with_the_message(make_app) -> None:  # noqa: ANN001
    engine = FlushingEngine()
    app = make_app(engine)
    app.handle_utterance("one")
    engine.in_flight = ["two"]
    app.hotkey_pressed()
    assert app.typist.events == ["one two ", "<ENTER>"]


def test_no_second_enter_after_a_spoken_submit(make_app) -> None:  # noqa: ANN001
    """The words in flight ended with "send it": that sent the message,
    so the key adds no extra Enter."""
    engine = FlushingEngine()
    app = make_app(engine)
    engine.in_flight = ["ship it, send it"]
    app.hotkey_pressed()
    assert app.typist.events == ["ship it ", "<ENTER>"]


def test_hotkey_with_nothing_held_presses_enter(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.hotkey_pressed()
    assert app.typist.events == ["<ENTER>"]


def test_show_key_types_without_enter(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.handle_utterance("read this first")
    app.show_pressed()
    assert app.typist.events == ["read this first "]
    assert app._state.name == "ACTIVE"
    assert app.current_note().startswith("Typed.")


def test_show_key_with_nothing_held_does_nothing(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.show_pressed()
    assert app.typist.events == []
    assert app.current_note() == ""


def test_pause_key_pauses_and_main_hotkey_resumes(make_app) -> None:  # noqa: ANN001
    engine = FlushingEngine()
    app = make_app(engine)
    app.handle_utterance("half a thought")
    app.toggle()  # what pause_hotkey is bound to
    assert app._state.name == "PAUSED"
    assert app.typist.events == ["half a thought "]
    app._last_toggle = 0.0
    app.hotkey_pressed()
    assert app._state.name == "ACTIVE"
    assert app.typist.events == ["half a thought "]


def test_keys_do_nothing_while_paused(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.toggle()
    app.release_held(enter=True)
    app.show_pressed()
    assert app.typist.events == []


def test_without_pause_hotkey_the_hotkey_still_pauses(make_app) -> None:  # noqa: ANN001
    app = make_app(pause_hotkey="")
    app.handle_utterance("half a thought")
    app.hotkey_pressed()
    assert app._state.name == "PAUSED"
    assert app.typist.events == ["half a thought "]


def test_keys_are_bound_only_when_configured(monkeypatch, make_app) -> None:  # noqa: ANN001
    import voxtype.hotkey as hotkey_mod

    seen: list[list] = []

    def fake_start(bindings, double_tap=None):  # noqa: ANN001, ANN202
        seen.append(bindings)
        return object()

    monkeypatch.setattr(hotkey_mod, "start_hotkeys", fake_start)
    monkeypatch.setattr(hotkey_mod, "check_permissions", lambda: [])
    app = make_app()
    app._start_hotkey_listener()
    chords = [b[0] for b in seen[-1]]
    assert {"<ctrl>+;", "<ctrl>+<shift>+;", "<ctrl>+."} <= set(chords)
    show = next(b for b in seen[-1] if b[0] == "<ctrl>+.")
    assert show[2]() is True  # taken from other apps while listening
    make_app(pause_hotkey="")._start_hotkey_listener()
    chords = [b[0] for b in seen[-1]]
    assert "<ctrl>+." in chords and "<ctrl>+<shift>+;" not in chords
    make_app(show_hotkey="", pause_hotkey="")._start_hotkey_listener()
    assert "<ctrl>+." not in [b[0] for b in seen[-1]]


def test_sample_config_documents_the_keys() -> None:
    text = sample_config()
    assert 'pause_hotkey = ""' in text and 'show_hotkey = ""' in text


def test_hotkey_settings_must_be_strings() -> None:
    with pytest.raises(ValueError, match="show_hotkey"):
        Config(show_hotkey=1).validate()  # type: ignore[arg-type]


def test_a_chord_fired_twice_submits_once(make_app) -> None:  # noqa: ANN001
    app = make_app()
    app.handle_utterance("fix the build")
    app.hotkey_pressed()
    app.hotkey_pressed()  # the keyboard repeated the chord
    assert app.typist.events == ["fix the build ", "<ENTER>"]


def test_a_bad_pause_hotkey_leaves_the_hotkey_pausing(  # noqa: ANN001
    monkeypatch, make_app
) -> None:
    import voxtype.hotkey as hotkey_mod

    monkeypatch.setattr(
        hotkey_mod, "start_hotkeys", lambda b, double_tap=None: object()
    )
    monkeypatch.setattr(hotkey_mod, "check_permissions", lambda: [])
    app = make_app(pause_hotkey="<ctrl>+<shft>+;")
    app._start_hotkey_listener()
    app.handle_utterance("half a thought")
    app.hotkey_pressed()
    assert app._state.name == "PAUSED"


def test_submit_right_after_show_still_presses_enter(make_app) -> None:  # noqa: ANN001
    """Both presses were read before the engine finished: the show types
    the text, and the later submit still presses Enter."""
    queued: list = []

    class SlowEngine(FlushingEngine):
        def request_flush_then(self, done) -> None:  # noqa: ANN001
            queued.append(done)

    app = make_app(SlowEngine())
    app.handle_utterance("read this")
    app.show_pressed()
    app._last_release = 0.0
    app.hotkey_pressed()
    for done in queued:
        done()
    assert app.typist.events == ["read this ", "<ENTER>"]


def test_no_sent_note_when_the_prompt_asks_first(make_app) -> None:  # noqa: ANN001
    app = make_app(held_max_words=3)
    app.handle_utterance("one two three four five")
    app.hotkey_pressed()
    assert app.typist.events == []
    assert app.current_note() != "Sent."
