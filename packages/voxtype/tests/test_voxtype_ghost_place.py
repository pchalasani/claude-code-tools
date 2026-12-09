"""Where the ghost sits: default spot, saved spot, the note above it."""

from __future__ import annotations

from pathlib import Path

from voxtype import ghost_place as gp

SCREEN = (0.0, 0.0, 1440.0, 900.0)
SIZE = (210.0, 240.0)


def test_default_is_bottom_right() -> None:
    x, y = gp.default_origin(SCREEN, SIZE)
    assert (x, y) == (1440 - 210 - gp.MARGIN_RIGHT, gp.MARGIN_BOTTOM)


def test_saved_spot_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "ghost-position.json"
    assert gp.load_origin([SCREEN], SIZE, path) is None
    gp.save_origin((300.0, 200.0), path)
    assert gp.load_origin([SCREEN], SIZE, path) == (300.0, 200.0)


def test_spot_off_every_screen_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "ghost-position.json"
    gp.save_origin((3000.0, 200.0), path)  # on a display now unplugged
    assert gp.load_origin([SCREEN], SIZE, path) is None
    second = (1440.0, 0.0, 1920.0, 1080.0)
    assert gp.load_origin([SCREEN, second], SIZE, path) == (3000.0, 200.0)


def test_garbled_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "ghost-position.json"
    path.write_text("not json")
    assert gp.load_origin([SCREEN], SIZE, path) is None


def test_note_is_centered_above_the_ghost() -> None:
    x, y = gp.note_origin((500.0, 40.0, *SIZE), (440.0, 52.0), [SCREEN])
    assert (x, y) == (500 + 105 - 220, 40 + 240 - 40)


def test_note_stays_on_screen_at_the_right_edge() -> None:
    ghost = (*gp.default_origin(SCREEN, SIZE), *SIZE)
    x, _ = gp.note_origin(ghost, (440.0, 52.0), [SCREEN])
    assert x == 1440 - 440
