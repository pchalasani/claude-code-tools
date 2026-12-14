"""Decoding a held message again, whole, before typing it."""

from __future__ import annotations

import types

import numpy as np
import pytest

from voxtype.redecode import Piece, SegmentLog, piece, whole_text

RATE = 16000


class Keys:
    def __init__(self) -> None:
        self.events: list[str] = []

    def type_text(self, text: str) -> None:
        self.events.append(text)

    def press_enter(self) -> None:
        self.events.append("<ENTER>")


@pytest.fixture
def make_app(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    import voxtype.app as app_mod
    from voxtype.config import Config

    def make(**kw):  # noqa: ANN003, ANN202
        cfg = Config(
            sounds=False, overlay=False, copy_to_clipboard=False,
            strip_fillers=False, **kw,
        )
        cfg.validate()
        monkeypatch.setattr(app_mod, "Typist", Keys)
        return app_mod.VoiceTypeApp(cfg)

    return make


def tone(n: int) -> np.ndarray:
    """A distinct, non-silent half-second segment."""
    return np.full(RATE // 2, 0.01 * n, np.float32)


class FakeModel:
    """Short pieces come back badly; the whole message comes back right."""

    def __init__(self, pieces: dict[float, str], whole: str) -> None:
        self.pieces, self.whole, self.calls = pieces, whole, []

    def __call__(self, samples: np.ndarray, rate: int) -> str:
        self.calls.append(samples.size)
        if samples.size > RATE // 2:
            return self.whole
        return self.pieces.get(round(float(samples[0]), 2), "")


def engine_for(model: FakeModel) -> types.SimpleNamespace:
    log = SegmentLog()
    return types.SimpleNamespace(
        segments=log, transcribe=log.wrap(model), transcribe_whole=model
    )


def test_segments_are_numbered_and_joined() -> None:
    log = SegmentLog()
    hear = log.wrap(lambda s, r: "x")
    hear(np.zeros(100, np.float32), RATE)  # warm-up: not logged
    for n in (1, 2, 3):
        hear(tone(n), RATE)
    assert log.last_seq == 3
    groups, rate = log.audio(1, 3)
    assert rate == RATE and len(groups) == 1
    assert groups[0].size > 3 * (RATE // 2)
    assert log.audio(2, 4) is None
    groups, _ = log.audio(1, 3, group_seconds=1.0)
    assert len(groups) == 2  # 0.5 s segments: two fit a 1 s group


def test_old_segments_are_dropped() -> None:
    log = SegmentLog(keep_seconds=1.0)
    hear = log.wrap(lambda s, r: "x")
    for n in range(1, 5):
        hear(tone(n), RATE)
    assert log.audio(1, 2) is None
    assert log.audio(3, 4) is not None


def test_piece_keeps_its_segment() -> None:
    eng = types.SimpleNamespace(segments=types.SimpleNamespace(last_seq=7))
    p = piece("hello", eng, [])
    assert isinstance(p, Piece) and p == "hello" and (p.seq, p.first) == (7, 7)
    assert piece("more", eng, [p]).first == 7
    assert piece("hello", None, []).seq == 0  # not logged


def test_whole_text_fills_in_what_short_pieces_lost() -> None:
    model = FakeModel(
        {0.01: "Yeah.", 0.03: "a whole class of bugs"},
        "Yeah, this is a fix that will catch",
    )
    eng = engine_for(model)
    eng.transcribe(tone(1), RATE)  # "Yeah."
    eng.transcribe(tone(2), RATE)  # empty: "fix that will catch"
    last = eng.transcribe(tone(3), RATE)
    pieces = [Piece("Yeah.", 1, 1), Piece(last, 3, 1)]
    msgs: list[str] = []
    assert whole_text(eng, pieces, msgs.append) == (
        "Yeah, this is a fix that will catch a whole class of bugs"
    )
    assert msgs[0].startswith("decoded the message again:")


@pytest.mark.parametrize(
    "pieces",
    [
        [Piece("only", 1, 1)],  # one piece: nothing to gain
        [Piece("a", 1, 1), Piece("b", 2, 1)],  # nothing between: same audio
        [Piece("a", 1, 1), Piece("b", 3, 3)],  # two messages (prompt merge)
        ["a", "b c"],  # not logged (tests, joined phrases)
    ],
)
def test_whole_text_skips(pieces: list[str]) -> None:
    eng = engine_for(FakeModel({}, "something else entirely"))
    for n in (1, 2, 3):
        eng.transcribe(tone(n), RATE)
    assert whole_text(eng, pieces, lambda m: None) is None


def test_whole_text_keeps_pieces_when_decode_loses_words() -> None:
    eng = engine_for(FakeModel({}, "short"))
    for n in (1, 2, 3, 4):
        eng.transcribe(tone(n), RATE)
    pieces = [
        Piece("one two three", 1, 1), Piece("four five six", 2, 1), Piece("x", 4, 1)
    ]
    assert whole_text(eng, pieces, lambda m: None) is None


def test_held_message_is_typed_from_the_whole_decode(make_app) -> None:  # noqa: ANN001
    model = FakeModel(
        {0.01: "Yeah.", 0.03: "a whole class of bugs, send it"},
        "Yeah, this is a fix that will catch",
    )
    app = make_app(mode="vad")
    app._engine = engine_for(model)
    for n in (1, 2, 3):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.flush_deliveries()
    assert app.typist.events == [
        "Yeah, this is a fix that will catch a whole class of bugs ",
        "<ENTER>",
    ]


def test_discarded_speech_never_comes_back(make_app) -> None:  # noqa: ANN001
    model = FakeModel(
        {0.01: "keep this", 0.02: "private words", 0.03: "and this, send it"},
        "DISCARDED AUDIO WAS DECODED",
    )
    app = make_app(mode="vad")
    app._engine = engine_for(model)
    app._ready.set()
    app.handle_utterance(app._engine.transcribe(tone(1), RATE))
    app.handle_utterance(app._engine.transcribe(tone(2), RATE))
    app.discard()
    app._discard_until = 0.0
    app._discards_pending = 0
    app.handle_utterance(app._engine.transcribe(tone(3), RATE))
    app.flush_deliveries()
    assert app.typist.events == ["and this ", "<ENTER>"]


def test_prompt_merge_types_each_message_as_heard(make_app) -> None:  # noqa: ANN001
    model = FakeModel(
        {
            0.01: "first message has enough words, send it",
            0.02: "discard this private sentence",
            0.03: "second message, send it",
        },
        "DISCARDED AUDIO WAS DECODED",
    )
    app = make_app(mode="vad", held_max_words=3)
    app._engine = engine_for(model)
    app._ready.set()
    for n in (1, 2):
        app.handle_utterance(app._engine.transcribe(tone(n), RATE))
    app.discard()
    app._discard_until = 0.0
    app._discards_pending = 0
    app.handle_utterance(app._engine.transcribe(tone(3), RATE))
    app.flush_deliveries()
    app._answer("all")
    app.flush_deliveries()
    assert app.typist.events == [
        "first message has enough words second message ", "<ENTER>"
    ]


def test_whole_decode_runs_off_the_capture_thread(make_app) -> None:  # noqa: ANN001
    import threading

    threads: list[str] = []

    class Recording(FakeModel):
        def __call__(self, samples: np.ndarray, rate: int) -> str:
            if samples.size > RATE // 2:
                threads.append(threading.current_thread().name)
            return super().__call__(samples, rate)

    model = Recording({0.01: "Yeah.", 0.03: "the rest, send it"}, "Yeah, the middle")
    app = make_app(mode="vad")  # no LLM cleanup: deliveries were inline
    app._engine = engine_for(model)
    for n in (1, 2, 3):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.flush_deliveries()
    assert threads and threads[0] != threading.current_thread().name
    assert app.typist.events == ["Yeah, the middle the rest ", "<ENTER>"]


def test_recovered_words_never_skip_the_large_paste_prompt(make_app) -> None:  # noqa: ANN001
    model = FakeModel(
        {0.01: "one two", 0.03: "three, send it"},
        "one two and a television talking for a long while",
    )
    app = make_app(mode="vad", held_max_words=5)
    app._engine = engine_for(model)
    for n in (1, 2, 3):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.flush_deliveries()
    assert app.typist.events == ["one two three ", "<ENTER>"]


def test_later_message_never_overtakes_a_queued_one(make_app) -> None:  # noqa: ANN001
    import threading

    gate = threading.Event()

    class Slow(FakeModel):
        def __call__(self, samples: np.ndarray, rate: int) -> str:
            if samples.size > RATE // 2:
                gate.wait(5)
            return super().__call__(samples, rate)

    model = Slow(
        {0.01: "first", 0.03: "end, send it", 0.04: "second, send it"},
        "first middle",
    )
    app = make_app(mode="vad")
    app._engine = engine_for(model)
    for n in (1, 2, 3, 4):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    gate.set()
    app.flush_deliveries()
    assert app.typist.events == [
        "first middle end ", "<ENTER>", "second ", "<ENTER>"
    ]


def test_prompt_answer_decodes_off_the_calling_thread(make_app) -> None:  # noqa: ANN001
    import threading

    threads: list[str] = []

    class Recording(FakeModel):
        def __call__(self, samples: np.ndarray, rate: int) -> str:
            if samples.size > RATE // 2:
                threads.append(threading.current_thread().name)
            return super().__call__(samples, rate)

    model = Recording(
        {0.01: "one two three", 0.03: "four five, send it"},
        "one two three and more",
    )
    app = make_app(mode="vad", held_max_words=3)
    app._engine = engine_for(model)
    for n in (1, 2, 3):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.flush_deliveries()
    assert app._is_asking()
    app._answer("all")
    app.flush_deliveries()
    assert threads and threads[0] != threading.current_thread().name
    assert app.typist.events == ["one two three and more four five ", "<ENTER>"]


def test_pause_release_decodes_off_the_calling_thread(make_app) -> None:  # noqa: ANN001
    import threading

    threads: list[str] = []

    class Recording(FakeModel):
        def __call__(self, samples: np.ndarray, rate: int) -> str:
            if samples.size > RATE // 2:
                threads.append(threading.current_thread().name)
            return super().__call__(samples, rate)

    model = Recording({0.01: "one", 0.03: "three"}, "one two")
    app = make_app(mode="vad")
    app._engine = engine_for(model)
    app._ready.set()
    for n in (1, 2, 3):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.toggle()  # pause: releases what is held, without Enter
    app.flush_deliveries()
    assert threads and threads[0] != threading.current_thread().name
    assert app.typist.events == ["one two three "]


def test_last_part_is_what_was_said_since_the_last_long_silence() -> None:
    from voxtype.redecode import last_part

    def p(text: str, at: float, secs: float = 2.0) -> Piece:
        return Piece(text, 0, 0, at, secs)

    tv = [p("Okay.", 100), p("Right.", 111), p("S.", 131)]  # TV, hours ago
    said = [p("Yeah, so", 313), p("enable eleven AM", 318), p("too long", 321)]
    assert last_part(tv + said) == 3
    assert last_part(tv + said, max_words=4) == 5  # never over the cap
    assert last_part([p("x", 1)]) == 0
    assert last_part(["plain", "strings"]) == 1  # no times: last piece only


def test_answer_last_types_the_whole_last_part(make_app, monkeypatch) -> None:  # noqa: ANN001
    import voxtype.redecode as rd

    clock = [1000.0]
    monkeypatch.setattr(rd.time, "monotonic", lambda: clock[0])
    app = make_app(mode="vad", held_max_words=8)
    app._ready.set()
    for at, text in [
        (1000, "television talk one two three"),
        (1010, "more television four five six"),
        (4000, "Yeah, so"),
        (4005, "enable eleven AM"),
        (4008, "too long, send it"),
    ]:
        clock[0] = at
        app.handle_utterance(text)
    app.flush_deliveries()
    assert app._is_asking()
    app._answer("last")
    app.flush_deliveries()
    assert app.typist.events == ["Yeah, so enable eleven AM too long ", "<ENTER>"]


def test_last_part_without_segment_lengths_counts_speech_time() -> None:
    from voxtype.redecode import last_part

    long = " ".join(["word"] * 50)  # ~20 s of speech, said in one go
    pieces = [Piece("before", 0, 0, 100.0), Piece(long, 0, 0, 121.0)]
    assert last_part(pieces) == 0


def test_answer_last_keeps_the_cap_after_decoding_again(make_app) -> None:  # noqa: ANN001
    model = FakeModel(
        {0.01: "tv tv tv tv tv tv", 0.02: "one", 0.04: "two, send it"},
        "one and many recovered words beyond the cap",
    )
    app = make_app(mode="vad", held_max_words=5)
    app._engine = engine_for(model)
    for n in (1, 2, 3, 4):
        text = app._engine.transcribe(tone(n), RATE)
        if text:
            app.handle_utterance(text)
    app.flush_deliveries()
    assert app._is_asking()
    app._answer("last")
    app.flush_deliveries()
    typed = app.typist.events[0]
    assert len(typed.split()) <= 5 and "recovered" not in typed
