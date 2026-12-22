"""Parse tmux ``window_layout`` strings into a split tree.

``{...}`` holds cells side by side and ``[...]`` stacks them; each cell is
``WxH,X,Y`` followed by either ``,PANE`` or a nested group. Example::

    a1b2,216x50,0,0{80x50,0,0,35,65x50,81,0,36,71x50,147,0,37}
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Node:
    """A layout cell: a pane (``pane`` set) or a row/column of cells.

    Attributes:
        width: Cell width in columns.
        height: Cell height in rows.
        pane: tmux pane id such as ``%35`` for a leaf, else None.
        axis: ``"right"`` for a ``{...}`` row, ``"below"`` for a ``[...]``
            column, None for a leaf.
        children: Sub-cells of a row or column, in order.
    """

    width: int
    height: int
    pane: str | None = None
    axis: str | None = None
    children: list["Node"] = field(default_factory=list)

    def first_pane(self) -> str:
        """Pane id at this cell's top-left (it fills the anchor block)."""
        node = self
        while node.pane is None:
            node = node.children[0]
        return node.pane

    def panes(self) -> list[str]:
        """Every pane id in the cell, in layout order."""
        if self.pane:
            return [self.pane]
        return [p for c in self.children for p in c.panes()]


def parse_layout(layout: str) -> Node:
    """Parse a tmux window_layout string.

    Raises:
        ValueError: On a malformed layout.
    """
    if "," not in layout:
        raise ValueError(f"bad layout: {layout[:40]!r}")
    node, rest = _parse_cell(layout.split(",", 1)[1])  # drop the checksum
    if rest:
        raise ValueError(f"trailing layout text: {rest[:40]!r}")
    return node


def _parse_cell(s: str) -> tuple[Node, str]:
    m = re.match(r"(\d+)x(\d+),\d+,\d+", s)
    if not m:
        raise ValueError(f"bad layout cell: {s[:40]!r}")
    node = Node(int(m.group(1)), int(m.group(2)))
    s = s[m.end() :]
    if s.startswith(","):
        m = re.match(r",(\d+)", s)
        if not m:
            raise ValueError(f"bad pane id: {s[:20]!r}")
        node.pane = "%" + m.group(1)
        return node, s[m.end() :]
    if not s or s[0] not in "{[":
        raise ValueError(f"bad layout group: {s[:20]!r}")
    close = "}" if s[0] == "{" else "]"
    node.axis = "right" if s[0] == "{" else "below"
    s = s[1:]
    while True:
        child, s = _parse_cell(s)
        node.children.append(child)
        if s[:1] == ",":
            s = s[1:]
        elif s[:1] == close:
            return node, s[1:]
        else:
            raise ValueError(f"bad layout separator: {s[:20]!r}")


def split_ratios(node: Node) -> list[int]:
    """Percent for each successive split that rebuilds ``node``'s children.

    Rex splits one block in two at a time: split ``i`` divides the block
    holding children ``i-1..n`` and gives the new block children ``i..n``.
    Ratios are clamped to 1..99, which Rex accepts.
    """
    size = [c.width if node.axis == "right" else c.height for c in node.children]
    return [
        min(99, max(1, round(100 * sum(size[i:]) / sum(size[i - 1 :]))))
        for i in range(1, len(size))
    ]
