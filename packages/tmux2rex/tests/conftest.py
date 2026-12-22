"""Shared test fixtures."""

from __future__ import annotations

import pytest


def _build(tmp_path) -> dict:
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    for d in (a, b, c):
        d.mkdir(exist_ok=True)
    tree = {
        "split": {
            "direction": "horizontal",
            "ratio": 0.7,
            "before": {"block_id": "block:A", "rect": [0, 0, 0.7, 1]},
            "after": {
                "split": {
                    "direction": "vertical",
                    "ratio": 0.25,
                    "before": {"block_id": "block:B", "rect": [0.7, 0, 0.3, 0.25]},
                    "after": {"block_id": "block:C", "rect": [0.7, 0.25, 0.3, 0.75]},
                }
            },
        }
    }
    win = {
        "window_id": "window:1",
        "label": "main",
        "layers": [{"kind": "tiled", "layout": tree, "blocks": []}],
    }
    blocks = [
        {"block_id": "block:A", "key": "proj/A", "label": "notes",
         "pane_current_path": str(a), "command": "cd /x && sleep 4242",
         "exact": True},
        {"block_id": "block:B", "key": "proj/B", "label": "shell",
         "pane_current_path": str(b), "command": None},
        {"block_id": "block:C", "key": "proj/C", "label": "shell",
         "pane_current_path": str(c),
         "command": "# codex was running here, but it cannot be resumed: x",
         "exact": False},
    ]
    return {"sessions": [{"session_id": "session:1", "label": "proj",
                          "windows": [win], "blocks": blocks}]}


@pytest.fixture
def make_snap():
    """Builds a small rexsnap snapshot (one session, three panes) in a folder."""
    return _build

