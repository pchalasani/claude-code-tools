"""rex2hc: the plan it makes from a snapshot, and how Rex sizes become the
Herdr app's split weights. (A real run needs the Herdr desktop app; it was
checked by hand against it.)"""

from __future__ import annotations

from tmux2rex.rex2hc import HerdrApp, _even, _weigh, migrate


def test_plan_builds_on_the_machine_and_prefills_quoted(tmp_path, make_snap):
    h = HerdrApp(plan=True, machine="moby", app="/nonexistent/herdr-app",
                 hc="/nonexistent/herdr-core")
    res = migrate(h, make_snap(tmp_path))
    cmds = "\n".join(h.printed)
    assert res["built"] == ["proj"]
    assert "space.new" in cmds and '"machine": "moby"' in cmds and '"focus": false' in cmds
    assert "proj (rex2hc: incomplete)" in cmds and "space.rename" in cmds
    assert cmds.count("pane.split") == 2 and '"direction": "down"' in cmds
    assert "pane.rename" in cmds and "notes" in cmds
    # Commands go onto the command line through print -z, quoted; nothing runs.
    assert "print -rz --" in cmds and "sleep 4242" in cmds
    assert [q["exact"] for q in res["queued"]] == [True, False]


def test_weights_follow_rex_rectangles():
    # Herdr flattens a + (b over c) into a row; Rex had a at 70%, b at 25%
    # of the right column.
    rects = {"pa": [0, 0, 0.7, 1], "pb": [0.7, 0, 0.3, 0.25], "pc": [0.7, 0.25, 0.3, 0.75]}
    root = {"type": "row", "children": [
        {"type": "block", "id": "pa", "size": {"weight": 0.5}},
        {"type": "column", "size": {"weight": 0.5}, "children": [
            {"type": "block", "id": "pb", "size": {"weight": 0.5}},
            {"type": "block", "id": "pc", "size": {"weight": 0.5}},
        ]},
    ]}
    _weigh(root, rects)
    w = [round(c["size"]["weight"], 3) for c in root["children"]]
    inner = [round(c["size"]["weight"], 3) for c in root["children"][1]["children"]]
    assert w == [0.7, 0.3] and inner == [0.25, 0.75]


def test_unknown_blocks_leave_weights_alone():
    root = {"type": "row", "children": [
        {"type": "block", "id": "pa", "size": {"weight": 0.5}},
        {"type": "block", "id": "zz", "size": {"weight": 0.5}},
    ]}
    _weigh(root, {"pa": [0, 0, 0.7, 1]})
    assert [c["size"]["weight"] for c in root["children"]] == [0.5, 0.5]


def test_balance_gives_every_column_and_row_the_same_share():
    # a | (b over c) | d: three equal columns; b and c split the middle evenly.
    root = {"type": "row", "children": [
        {"type": "block", "id": "a", "size": {"weight": 0.7}},
        {"type": "column", "size": {"weight": 0.2}, "children": [
            {"type": "block", "id": "b", "size": {"weight": 0.9}},
            {"type": "block", "id": "c", "size": {"weight": 0.1}},
        ]},
        {"type": "block", "id": "d", "size": {"weight": 0.1}},
    ]}
    _even(root)
    assert [round(c["size"]["weight"], 3) for c in root["children"]] == [0.333] * 3
    assert [c["size"]["weight"] for c in root["children"][1]["children"]] == [0.5, 0.5]


def test_balance_counts_nested_columns():
    # (a | b) next to c: a, b and c each get a third.
    root = {"type": "row", "children": [
        {"type": "row", "size": {"weight": 0.5}, "children": [
            {"type": "block", "id": "a"}, {"type": "block", "id": "b"}]},
        {"type": "block", "id": "c", "size": {"weight": 0.5}},
    ]}
    _even(root)
    assert [round(c["size"]["weight"], 3) for c in root["children"]] == [0.667, 0.333]


def test_balance_replaces_dragged_pixel_sizes():
    root = {"type": "row", "children": [
        {"type": "block", "id": "a", "size": {"px": 200}},
        {"type": "block", "id": "b", "size": {"weight": 0.9}},
    ]}
    _even(root)
    assert [c["size"] for c in root["children"]] == [{"weight": 0.5}, {"weight": 0.5}]

