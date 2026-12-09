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
    audio, rate = log.audio(1, 3)
    assert rate == RATE and audio.size > 3 * (RATE // 2)
    assert log.audio(2, 4) is None


def test_old_segments_are_dropped() -> None:
    log = SegmentLog(keep_seconds=1.0)
    hear = log.wrap(lambda s, r: "x")
    for n in range(1, 5):
        hear(tone(n), RATE)
    assert log.audio(1, 2) is None
    assert log.audio(3, 4) is not None


def test_piece_keeps_its_segment() -> None:
    eng = types.SimpleNamespace(segments=types.SimpleNamespace(last_seq=7))
    p = piece("hello", eng)
    assert isinstance(p, Piece) and p == "hello" and p.seq == 7
    assert type(piece("hello", None)) is str


def test_whole_text_fills_in_what_short_pieces_lost() -> None:
    model = FakeModel(
        {0.01: "Yeah.", 0.03: "a whole class of bugs"},
        "Yeah, this is a fix that will catch",
    )
    eng = engine_for(model)
    eng.transcribe(tone(1), RATE)  # "Yeah."
    eng.transcribe(tone(2), RATE)  # empty: "fix that will catch"
    last = eng.transcribe(tone(3), RATE)
    pieces = [Piece("Yeah.", 1), Piece(last, 3)]
    msgs: list[str] = []
    assert whole_text(eng, pieces, msgs.append) == (
        "Yeah, this is a fix that will catch a whole class of bugs"
    )
    assert msgs[0].startswith("decoded the message again:")


@pytest.mark.parametrize(
    "pieces",
    [
        [Piece("only", 1)],  # one piece: nothing to gain
        [Piece("a", 1), Piece("b", 2)],  # nothing between: same audio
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
    pieces = [Piece("one two three", 1), Piece("four five six", 2), Piece("x", 4)]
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
