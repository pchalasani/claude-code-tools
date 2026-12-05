"""``rex2hc``: recreate Rex sessions in the Herdr desktop app, passively.

The Herdr desktop app (``herdr-app``) shows terminals that herdr-core
(``hc``) runs, on this Mac or on machines added with ``hc machine add``.
Every Rex session becomes a Herdr space on the same machine, every Rex tab a
tab, and every pane a pane with the same split sizes, folder and name. Where
an agent ran, its resume command is put on the pane's command line, inside
single quotes, and never submitted. The shared steps live in
``migrate_core``; this module drives ``herdr-app`` and ``hc``.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import time

from tmux2rex import migrate_core as core
from tmux2rex.migrate_core import label_of, leaf_rects, tab_panes
from tmux2rex.rexsnap import split_plan

TOOL = "rex2hc"
# Shells whose command line a sent command can pre-fill without running it.
_PREFILL = {"zsh": "print -rz -- {}", "bash": "history -s -- {}"}


class HerdrApp:
    """Runs (or, with ``plan``, prints) Herdr app and herdr-core commands.

    Args:
        plan: Print the commands instead of running them.
        machine: The ``hc machine`` the spaces go on; None for this Mac.
        app: The ``herdr-app`` executable.
        hc: The herdr-core executable.
    """

    def __init__(
        self,
        plan: bool = False,
        machine: str | None = None,
        app: str = "herdr-app",
        hc: str = "herdr-core",
    ) -> None:
        self.plan, self.machine, self.app, self.hc_bin = plan, machine, app, hc
        self.printed: list[str] = []
        self.fake = 0
        self.term: dict[str, str] = {}  # pane id -> terminal address

    def _run(self, cmd: list[str], what: str) -> str:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        except FileNotFoundError as e:
            raise RuntimeError(f"{cmd[0]} not found: is the Herdr app installed?") from e
        if r.returncode:
            raise RuntimeError(f"{what}: {(r.stderr or r.stdout).strip()}")
        return r.stdout

    def do(self, command: str, **args: object) -> dict:
        """Run an app command (``herdr-app do``) and return its result."""
        body = {k: v for k, v in args.items() if v is not None}
        cmd = [self.app, "do", command, json.dumps(body)]
        if self.plan:
            self.printed.append(core.plan_line(cmd))
            self.fake += 1
            n, m = self.fake, f"{self.machine}/" if self.machine else ""
            return {"space": f"{m}planned-sp{n}", "tab": f"{m}planned-tb{n}",
                    "pane": f"{m}planned-p{n}", "terminal": f"{m}planned-t{n}"}
        out = self._run(cmd, f"herdr-app do {command}")
        try:
            return json.loads(out) if out.strip() else {}
        except ValueError:
            return {}

    def spaces(self) -> list[dict]:
        """The app's spaces (``herdr-app ls``) on this target's machine."""
        data = json.loads(self._run([self.app, "ls"], "herdr-app ls"))
        return [s for s in data.get("spaces", []) if s.get("machine") == self.machine]

    def hc(self, *args: str) -> dict:
        """Run a herdr-core command and return its JSON."""
        return json.loads(self._run([self.hc_bin, *args, "--json"], f"hc {args[0]}"))

    def rpc(self, method: str, params: dict) -> dict:
        """Call herdr-core's API (``hc connect``) once."""
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "hello", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}]
        try:
            r = subprocess.run([self.hc_bin, "connect"], capture_output=True, text=True,
                               input="".join(json.dumps(m) + "\n" for m in msgs),
                               timeout=30)
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"hc connect: {e}") from e
        for line in r.stdout.splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == 2:
                if "error" in m:
                    raise RuntimeError(f"hc {method}: {m['error']}")
                return m.get("result") or {}
        raise RuntimeError(f"hc {method}: no answer")

    # -- the migration target ---------------------------------------------

    def existing(self) -> set[str]:
        """Names of the spaces already on this machine."""
        return {s.get("name") for s in self.spaces()}

    def build(self, saved: dict) -> tuple[str | None, dict[str, str], list[str]]:
        """Create one space mirroring a saved Rex session."""
        return build_space(self, saved)

    def queue(self, pane: str, block: dict, cmd: str) -> str | None:
        """Put ``cmd``, quoted, on the pane's command line without running it."""
        text = core.queue_text(cmd)
        if text is None:
            return "command has control characters; not typed"
        term = self.term.get(pane, pane)
        if self.plan:
            self.printed.append(core.plan_line(
                [self.hc_bin, "send", term, _PREFILL["zsh"].format(shlex.quote(text))]))
            return None
        shell = wait_ready(self, term)
        if shell is None:
            return "shell not ready; command not typed"
        if shell not in _PREFILL:
            return f"its shell ({shell}) can't pre-fill a command; not typed"
        # The shell runs a builtin that puts the quoted command on its command
        # line (zsh) or in its history (bash): nothing else runs.
        self.hc("send", term, _PREFILL[shell].format(shlex.quote(text)))
        # bash: the command is the newest history entry; Up brings it back.
        return None

    def finish(self, handle: object, label: str) -> None:
        """Give the finished space its real name, and check it stuck: right
        after the sizes are written, the window may still be loading them,
        and an edit made in that moment can be lost."""
        for _ in range(5):
            self.do("space.rename", id=str(handle), name=label)
            if self.plan:
                return
            time.sleep(1.0)
            # Herdr trims names, so compare trimmed.
            if any(s.get("id") == handle and (s.get("name") or "").strip() == label.strip()
                   for s in self.spaces()):
                return
        raise RuntimeError(f"could not rename the new space to {label}")


def shell_of(term_info: dict) -> str | None:
    """The terminal's shell name if that shell is what's running in front."""
    fg = term_info.get("foreground") or {}
    if term_info.get("state") != "live" or fg.get("pid") != term_info.get("pid"):
        return None
    return (fg.get("name") or "").lstrip("-") or None


def wait_ready(h: HerdrApp, term: str, timeout: float = 20.0) -> str | None:
    """Wait until a terminal's own shell has been in front for a moment;
    return that shell's name (None on timeout)."""
    end, calm = time.time() + timeout, 0
    while time.time() < end:
        try:
            shell = shell_of(h.hc("get", term))
        except (RuntimeError, ValueError):
            shell = None
        calm = calm + 1 if shell else 0
        if calm >= 3:
            return shell
        time.sleep(0.35)
    return None


def pane_of(h: HerdrApp, terminal: str, timeout: float = 5.0) -> str | None:
    """The pane that shows a terminal (``herdr-app ls``), waiting briefly
    for a just-created one to be listed."""
    end = time.time() + timeout
    while True:
        for s in h.spaces():
            for t in s.get("tabs", []):
                for term in t.get("terminals", []):
                    if term.get("terminal") == terminal:
                        return term.get("pane")
        if time.time() > end:
            return None
        time.sleep(0.3)


def build_space(h: HerdrApp, saved: dict) -> tuple[str | None, dict[str, str], list[str]]:
    """Create one Herdr space mirroring a saved Rex session.

    Returns:
        The new space id (None if the session had no tabs), a map from Rex
        block ids to Herdr pane ids, and notes. The space keeps its
        temporary name until ``finish``.
    """
    by_id = {b["block_id"]: b for b in saved["blocks"]}
    folder = lambda bid: by_id.get(bid, {}).get("pane_current_path") or None  # noqa: E731
    space, mapping, notes, tabs = None, {}, [], []
    for w in saved["windows"]:
        tree, order, floats = tab_panes(w)
        notes += [f"floating pane {b[-12:]} became a split" for b in floats]
        if not order:
            continue
        first = order[0]
        if space is None:
            res = _with_folder(h, notes, "space.new", folder(first),
                               name=core.building(saved["label"], TOOL),
                               machine=h.machine, tab=label_of(w), focus=False)
            space = res["space"]
        else:
            res = _with_folder(h, notes, "tab.new", folder(first), space=space,
                               name=label_of(w), focus=False)
        term = res["terminal"]
        root = res.get("pane") or (f"planned-root-{term}" if h.plan else pane_of(h, term))
        if not root:
            # Stop here: the space keeps its "incomplete" name, so a retry
            # reports it instead of treating it as finished.
            raise RuntimeError(f"{saved['label']}: a new tab's pane never appeared in "
                               "the window; the space is left marked incomplete")
        mapping[first], h.term[root] = root, term
        for anchor, new, side, _pct in split_plan(tree):
            res = h.do("pane.split", direction="right" if side == "right" else "down",
                       pane=mapping[anchor])
            mapping[new], h.term[res["pane"]] = res["pane"], res["terminal"]
        for b in floats:
            res = h.do("pane.split", direction="down", pane=mapping[order[-1]])
            mapping[b], h.term[res["pane"]] = res["pane"], res["terminal"]
        for old in order + floats:
            if label_of(by_id.get(old)):
                h.do("pane.rename", pane=mapping[old], name=by_id[old]["label"])
        tabs.append((tree, order))
    if space is None:
        return None, mapping, notes
    # Splits open in one folder: move each pane to its Rex folder.
    for bid, pane in mapping.items():
        want = folder(bid)
        if want and not h.plan:
            note = goto_folder(h, h.term[pane], want)
            if note:
                notes.append(f"pane {bid[-12:]}: {note}")
    notes += set_sizes(h, space, mapping, [t[0] for t in tabs])
    return space, mapping, notes


def shell_cwd(h: HerdrApp, term: str) -> str:
    """The folder the terminal's shell is in now (not where it started)."""
    info = h.hc("get", term)
    return ((info.get("foreground") or {}).get("cwd") or info.get("cwd") or "").rstrip("/")


def _with_folder(h: HerdrApp, notes: list[str], command: str, folder: str | None,
                 **args: object) -> dict:
    """Run a command that opens a terminal in ``folder``; if Herdr refuses
    the folder (gone since the snapshot), open it in the default one."""
    try:
        return h.do(command, folder=folder, **args)
    except RuntimeError:
        if not folder:
            raise
        notes.append(f"folder {folder} refused (gone?); opened in the default one")
        return h.do(command, **args)


def goto_folder(h: HerdrApp, term: str, want: str) -> str | None:
    """``cd`` a new terminal's shell into ``want`` unless it is there; check
    that it got there."""
    if core.CONTROL.search(want):
        return "folder name has control characters; not typed"
    if wait_ready(h, term) is None:
        return "shell not ready; folder not set"
    if shell_cwd(h, term) == want.rstrip("/"):
        return None
    h.hc("send", term, f"cd -- {shlex.quote(want)}")
    end = time.time() + 5
    while time.time() < end:
        if shell_cwd(h, term) == want.rstrip("/"):
            return None
        time.sleep(0.3)
    return f"could not cd to {want} (gone?); its command was queued where the pane is"


def set_sizes(h: HerdrApp, space: str, mapping: dict[str, str], trees: list[dict]) -> list[str]:
    """Give each split the share it had in Rex.

    Splits open at equal sizes; the app keeps them as weights in its layout
    document on that machine, so the weights are set there directly, with
    the document's version guarding against a concurrent change.
    """
    rects: dict[str, list[float]] = {}
    for tree in trees:
        rects.update(leaf_rects(tree))
    pane_rect = {mapping[b].split("/")[-1]: r for b, r in rects.items() if b in mapping}
    if h.plan:
        h.printed.append(f"# then set split weights from Rex's sizes in {space}")
        return []
    sid = space.split("/")[-1]
    on = {"on": h.machine} if h.machine else {}
    want = {pane.split("/")[-1] for pane in mapping.values()}
    for _ in range(3):
        # The window saves its layout asynchronously: wait until every new
        # pane is in the document, or writing it would drop the late ones.
        end = time.time() + 10
        while True:
            doc = settled_doc(h, on)
            value, version = doc.get("value"), doc.get("version", 0)
            target = next((s for s in (value or {}).get("spaces", []) if s.get("id") == sid),
                          None)
            if target is not None and want <= _block_ids(target):
                break
            if time.time() > end:
                return ["layout document never showed every pane; sizes left equal"]
            time.sleep(0.5)
        for tab in target.get("tabs", []):
            _weigh(tab.get("root") or {}, pane_rect)
        try:
            h.rpc("doc.set", {"name": "herdr-app", "value": value, "version": version, **on})
            return []
        except RuntimeError:
            continue  # someone changed the document meanwhile: read it again
    return ["layout document kept changing; sizes left equal"]


def settled_doc(h: HerdrApp, on: dict, timeout: float = 6.0) -> dict:
    """The layout document once the window has stopped saving changes.

    The window writes its own edits (a rename, a split) a moment after
    making them; writing the document over an edit not yet saved would make
    the window lose it. So wait until the version holds still briefly.
    """
    doc = h.rpc("doc.get", {"name": "herdr-app", **on})
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.7)
        again = h.rpc("doc.get", {"name": "herdr-app", **on})
        if again.get("version") == doc.get("version"):
            return again
        doc = again
    return doc


def _block_ids(space: dict) -> set[str]:
    """Ids of the panes in a space's tabs, from the layout document."""
    out: set[str] = set()

    def walk(n: dict) -> None:
        if n.get("type") == "block" and n.get("id"):
            out.add(n["id"])
        for c in n.get("children", []):
            walk(c)

    for tab in space.get("tabs", []):
        walk(tab.get("root") or {})
    return out


def _weigh(node: dict, pane_rect: dict[str, list[float]]) -> tuple[float, float, float, float] | None:
    """Set the weights below ``node`` from its blocks' Rex rectangles;
    return the node's bounding box ``(x0, y0, x1, y1)``."""
    if node.get("type") == "block":
        r = pane_rect.get(node.get("id", ""))
        return (r[0], r[1], r[0] + r[2], r[1] + r[3]) if r else None
    boxes = [_weigh(c, pane_rect) for c in node.get("children", [])]
    if not boxes or any(b is None for b in boxes):
        return None
    horizontal = node.get("type") == "row"
    extents = [(b[2] - b[0]) if horizontal else (b[3] - b[1]) for b in boxes]
    total = sum(extents)
    if total > 0:
        for child, ext in zip(node["children"], extents):
            # A dragged divider stores px, which Herdr reads before weight.
            child["size"] = {**{k: v for k, v in (child.get("size") or {}).items()
                                if k != "px"}, "weight": ext / total}
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def migrate(h: HerdrApp, snap: dict, only: list[str] | None = None, queue: bool = True) -> dict:
    """Rebuild a snapshot's Rex sessions in the Herdr app."""
    return core.migrate(h, snap, TOOL, only, queue)


# -- herdr-balance ------------------------------------------------------------


def _span(node: dict, horizontal: bool) -> int:
    """How many panes ``node`` holds side by side along one axis."""
    if node.get("type") == "block":
        return 1
    spans = [_span(c, horizontal) for c in node.get("children", [])] or [1]
    along = (node.get("type") == "row") == horizontal
    return sum(spans) if along else max(spans)


def _even(node: dict) -> None:
    """Weights below ``node`` such that every column (in a row) and every
    row (in a column) of panes gets the same share, as Rex's balance does."""
    kids = node.get("children", [])
    if not kids:
        return
    horizontal = node.get("type") == "row"
    spans = [_span(c, horizontal) for c in kids]
    for child, n in zip(kids, spans):
        child["size"] = {**{k: v for k, v in (child.get("size") or {}).items()
                            if k != "px"}, "weight": n / sum(spans)}
        _even(child)


def balance(h: HerdrApp, tab: str | None = None) -> str:
    """Make every pane in a tab the same size (default: the shown tab).

    Returns:
        The tab balanced, as ``machine/tab`` or ``tab``.

    Raises:
        RuntimeError: If the tab is not found or the layout keeps changing.
    """
    if tab is None:
        tab = json.loads(h._run([h.app, "status"], "herdr-app status")).get("tab")
        if not tab:
            raise RuntimeError("no tab is shown in the Herdr window")
    machine, _, tid = tab.rpartition("/")
    on = {"on": machine} if machine else {}
    for _ in range(3):
        doc = settled_doc(h, on)
        value, version = doc.get("value") or {}, doc.get("version", 0)
        node = next((t for s in value.get("spaces", []) for t in s.get("tabs", [])
                     if t.get("id") == tid), None)
        if node is None:
            raise RuntimeError(f"tab {tab} is not in its machine's layout")
        _even(node.get("root") or {})
        try:
            h.rpc("doc.set", {"name": "herdr-app", "value": value, "version": version, **on})
            return tab
        except RuntimeError:
            continue  # the window saved meanwhile: read it again
    raise RuntimeError("the layout kept changing; nothing balanced")

