"""Cards: which panes count, when a card is rebuilt, and the card store."""

from pathlib import Path

from findpane.cards import (
    Card,
    Store,
    agent_pane,
    clean_tail,
    needs_refresh,
    refresh,
)
from findpane.config import Config, Host

APPS = ["claude-code", "codex", "pi"]


def pane(block: str = "block:1", app: str = "claude-code", state: str = "idle",
         at: str = "2026-12-20T10:00:00Z", title: str = "fix-login") -> dict:
    return {"session_id": "session:9", "session": "work", "block_id": block,
            "window_id": "window:3", "label": "shell", "title": title,
            "pwd": "file://mac.local/Users/me/Git/app",
            "records": [{"app": app, "effective_app": app, "state": state,
                         "updated_at": at}]}


def test_agent_pane_reads_the_agent_record() -> None:
    p = agent_pane(pane(), APPS)
    assert p == {"app": "claude-code", "state": "idle",
                 "status_at": "2026-12-20T10:00:00Z", "cwd": "/Users/me/Git/app",
                 "owner_pid": 0}


def test_plain_shells_and_other_programs_are_not_agents() -> None:
    shell = pane()
    shell["records"] = []
    assert agent_pane(shell, APPS) is None
    assert agent_pane(pane(app="cargo"), APPS) is None


def test_agent_record_from_a_nested_reporter_still_counts() -> None:
    p = pane()
    p["records"] = [{"id": "build", "app": "cargo", "state": "working",
                     "updated_at": "x"},
                    {"effective_app": "codex", "state": "done", "updated_at": "y"}]
    assert agent_pane(p, APPS)["app"] == "codex"


def card(**kw: str) -> Card:
    base = dict(id="moby/block:1", host="moby", session_id="session:9",
                session="work", window_id="window:3", block_id="block:1",
                label="shell", title="fix-login", cwd="/x", app="claude-code",
                state="idle", status_at="2026-12-20T10:00:00Z", summary="s")
    base.update(kw)
    return Card(**base)


def test_needs_refresh() -> None:
    info = agent_pane(pane(), APPS)
    assert needs_refresh(pane(), info, None)
    assert not needs_refresh(pane(), info, card())
    later = pane(at="2026-12-20T11:00:00Z")
    assert needs_refresh(later, agent_pane(later, APPS), card())
    renamed = pane(title="new-name")
    assert needs_refresh(renamed, agent_pane(renamed, APPS), card())


def test_a_working_agent_waits_for_its_turn_to_end() -> None:
    busy = pane(state="working", at="2026-12-20T11:00:00Z")
    assert not needs_refresh(busy, agent_pane(busy, APPS), card())


def test_clean_tail_drops_chrome_and_keeps_the_end() -> None:
    text = "\n".join(["old line"] * 5 + ["", "", "", "real work here",
                      "╭──────╮", "│ >    │", "╰──────╯", "  ⏵⏵ bypass  ", "last"])
    out = clean_tail(text, 3)
    assert out.splitlines() == ["real work here", "⏵⏵ bypass", "last"]
    assert "\n\n\n" not in clean_tail(text, 100)


def test_store_round_trip(tmp_path: Path) -> None:
    s = Store(tmp_path / "cards.json")
    assert s.load() == {}
    s.save({"moby/block:1": card()})
    assert s.load()["moby/block:1"] == card()


class Servers:
    """Canned Rex servers: a host's panes, or the error it fails with."""

    def __init__(self, panes: dict[str, list[dict] | Exception],
                 tails: dict[str, str]) -> None:
        self.panes, self.tail_text, self.asked = panes, tails, []

    def snapshot(self, host: Host) -> list[dict]:
        got = self.panes[host.name]
        if isinstance(got, Exception):
            raise got
        return got

    def tails(self, host: Host, wanted: list[tuple[str, str]],
              lines: int) -> dict[str, str]:
        self.asked += [b for _, b in wanted]
        return {b: self.tail_text.get(b, "") for _, b in wanted}


def config(tmp_path: Path, *names: str) -> Config:
    return Config(hosts=[Host(name=n) for n in names], state_dir=tmp_path)


def test_refresh_builds_keeps_and_drops_cards(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [pane("block:1"), pane("block:2", app="codex")]},
                  {"block:1": "login bug\nfixed", "block:2": "docs"})
    rep = refresh(cfg, store, srv)
    assert rep["ran"] and rep["hosts"]["moby"] == {
        "ok": True, "agents": 2, "rebuilt": 2, "error": None}
    cards = store.load()
    assert cards["moby/block:1"].summary == "login bug\nfixed"
    assert cards["moby/block:2"].app == "codex"

    # Nothing changed: no tails are read again.
    srv.asked = []
    rep = refresh(cfg, store, srv)
    assert srv.asked == [] and rep["hosts"]["moby"]["rebuilt"] == 0

    # A pane that went away loses its card.
    srv.panes["moby"] = [pane("block:2", app="codex")]
    refresh(cfg, store, srv)
    assert list(store.load()) == ["moby/block:2"]


def test_an_unreachable_host_keeps_its_cards(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby", "mini")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [pane("block:1")], "mini": [pane("block:7")]}, {})
    refresh(cfg, store, srv)
    srv.panes["mini"] = RuntimeError("ssh: connect timed out")
    rep = refresh(cfg, store, srv)
    assert rep["hosts"]["mini"]["ok"] is False
    assert "timed out" in rep["hosts"]["mini"]["error"]
    assert set(store.load()) == {"moby/block:1", "mini/block:7"}


def test_a_summarizer_writes_the_card(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    cfg.hosts[0].summarizer = "local"
    seen = []

    def summarize(host: Host, c: Card, tail: str) -> str:
        seen.append((host.name, c.title, tail))
        return "Fixing the login bug"

    srv = Servers({"moby": [pane()]}, {"block:1": "lots of output"})
    refresh(cfg, Store(tmp_path / "c.json"), srv, summarize=summarize)
    assert seen == [("moby", "fix-login", "lots of output")]
    assert Store(tmp_path / "c.json").load()["moby/block:1"].summary == (
        "Fixing the login bug")


def test_a_failed_summary_falls_back_to_the_tail(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    cfg.hosts[0].summarizer = "local"

    def broken(host: Host, c: Card, tail: str) -> str:
        raise RuntimeError("model down")

    srv = Servers({"moby": [pane()]}, {"block:1": "raw tail"})
    rep = refresh(cfg, Store(tmp_path / "c.json"), srv, summarize=broken)
    assert Store(tmp_path / "c.json").load()["moby/block:1"].summary == "raw tail"
    assert "model down" in rep["hosts"]["moby"]["error"]


def test_a_pane_rex_could_not_read_keeps_its_card(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [pane("block:1")]}, {"block:1": "work"})
    refresh(cfg, store, srv)
    broken = pane("block:1")
    broken.update(records=[], failed="program_status: busy")
    srv.panes["moby"] = [broken]
    rep = refresh(cfg, store, srv)
    assert "busy" in rep["hosts"]["moby"]["error"]
    assert store.load()["moby/block:1"].summary == "work"


def test_an_unread_screen_keeps_the_old_card_and_retries(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [pane("block:1")]}, {"block:1": "first"})
    refresh(cfg, store, srv)

    later = pane("block:1", at="2026-12-20T12:00:00Z")
    srv.panes["moby"] = [later]
    srv.tails = lambda host, wanted, lines: {}  # type: ignore[method-assign]
    rep = refresh(cfg, store, srv)
    assert rep["hosts"]["moby"]["rebuilt"] == 0
    assert "couldn't be read" in rep["hosts"]["moby"]["error"]
    kept = store.load()["moby/block:1"]
    assert kept.summary == "first" and kept.status_at == "2026-12-20T10:00:00Z"

    srv.tails = (  # type: ignore[method-assign]
        lambda host, wanted, lines: {"block:1": "second"})
    refresh(cfg, store, srv)
    assert store.load()["moby/block:1"].summary == "second"


def test_a_moved_pane_follows_its_new_session(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [pane("block:1")]}, {"block:1": "work"})
    refresh(cfg, store, srv)
    moved = pane("block:1")
    moved.update(session_id="session:new", session="other", window_id="window:8")
    srv.panes["moby"] = [moved]
    rep = refresh(cfg, store, srv)
    c = store.load()["moby/block:1"]
    assert rep["hosts"]["moby"]["rebuilt"] == 0
    assert (c.session_id, c.session, c.window_id) == (
        "session:new", "other", "window:8")


def test_unreadable_panes_fail_the_host(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    broken = pane("block:1")
    broken.update(records=[], failed="program_status: busy")
    rep = refresh(cfg, Store(tmp_path / "c.json"), Servers({"moby": [broken]}, {}))
    assert rep["hosts"]["moby"]["ok"] is False


def test_a_record_left_by_an_exited_agent_does_not_count() -> None:
    p = pane(state="done")
    p["records"][0]["owner"] = {"pid": 100}
    p["foreground_pid"] = 200
    assert agent_pane(p, APPS) is None
    p["foreground_pid"] = 100
    assert agent_pane(p, APPS) is not None


def test_a_summary_that_cannot_be_written_out_is_cleaned(tmp_path: Path) -> None:
    cfg = config(tmp_path, "moby")
    cfg.hosts[0].summarizer = "local"
    srv = Servers({"moby": [pane()]}, {"block:1": "tail"})
    refresh(cfg, Store(tmp_path / "c.json"), srv,
            summarize=lambda h, c, t: "ok \ud800 text")
    summary = Store(tmp_path / "c.json").load()["moby/block:1"].summary
    summary.encode("utf-8")
    assert summary.startswith("ok")


def test_another_agent_in_the_pane_rebuilds_its_card(tmp_path: Path) -> None:
    def owned(app: str, pid: int, state: str = "idle") -> dict:
        p = pane(app=app, state=state)
        p["records"][0]["owner"] = {"pid": pid}
        p["foreground_pid"] = pid
        return p

    cfg = config(tmp_path, "moby")
    store = Store(tmp_path / "cards.json")
    srv = Servers({"moby": [owned("claude-code", 10)]}, {"block:1": "claude"})
    refresh(cfg, store, srv)
    assert store.load()["moby/block:1"].owner_pid == 10
    srv.panes["moby"] = [owned("codex", 20, state="working")]
    srv.tail_text = {"block:1": "codex now"}
    rep = refresh(cfg, store, srv)
    c = store.load()["moby/block:1"]
    assert rep["hosts"]["moby"]["rebuilt"] == 1
    assert (c.app, c.owner_pid, c.summary) == ("codex", 20, "codex now")


def test_a_record_with_nothing_in_front_does_not_count() -> None:
    p = pane(state="done")
    p["records"][0]["owner"] = {"pid": 100}
    assert agent_pane(p, APPS) is None
