"""Where the ghost sits on screen, and remembering where it was dragged.

The ghost starts at the bottom right of the main screen. Drag it
elsewhere and the spot is saved next to the config, so it comes back
there; a spot no longer on any screen (a display was unplugged) falls
back to the default. Plain geometry, kept apart from overlay.py so it
can be tested without AppKit. Rectangles are (x, y, width, height) in
macOS screen coordinates (origin at the bottom left).
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH

Rect = tuple[float, float, float, float]

#: The saved spot: the ghost panel's bottom-left corner.
PLACE_PATH = DEFAULT_CONFIG_PATH.parent / "ghost-position.json"

#: Gap between the ghost panel and the screen's right and bottom edges.
MARGIN_RIGHT = 20.0
MARGIN_BOTTOM = 40.0


def default_origin(screen: Rect, size: tuple[float, float]) -> tuple[float, float]:
    """The bottom-right spot on ``screen`` (its area free of the Dock)."""
    x, y, w, _ = screen
    return x + w - size[0] - MARGIN_RIGHT, y + MARGIN_BOTTOM


def on_a_screen(
    origin: tuple[float, float], size: tuple[float, float], screens: list[Rect]
) -> bool:
    """Whether the panel's center lies on one of ``screens``."""
    cx, cy = origin[0] + size[0] / 2, origin[1] + size[1] / 2
    return any(
        x <= cx <= x + w and y <= cy <= y + h for x, y, w, h in screens
    )


def load_origin(
    screens: list[Rect], size: tuple[float, float], path: Path = PLACE_PATH
) -> tuple[float, float] | None:
    """The saved spot, if there is one and it is still on a screen."""
    try:
        data = json.loads(path.read_text())
        origin = (float(data["x"]), float(data["y"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return origin if on_a_screen(origin, size, screens) else None


def save_origin(origin: tuple[float, float], path: Path = PLACE_PATH) -> None:
    """Remember the spot; failing to write it only loses the spot."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"x": origin[0], "y": origin[1]}) + "\n")
    except OSError:
        pass


def note_origin(
    ghost: Rect, note_size: tuple[float, float], screens: list[Rect]
) -> tuple[float, float]:
    """Where the note goes: centered above the ghost, kept on its screen.

    Its bottom overlaps the ghost panel's empty headroom (40 points).
    """
    gx, gy, gw, gh = ghost
    x, y = gx + gw / 2 - note_size[0] / 2, gy + gh - 40
    cx, cy = gx + gw / 2, gy + gh / 2
    for sx, sy, sw, sh in screens:
        if sx <= cx <= sx + sw and sy <= cy <= sy + sh:
            x = min(max(x, sx), sx + sw - note_size[0])
            y = min(max(y, sy), sy + sh - note_size[1])
            break
    return x, y
