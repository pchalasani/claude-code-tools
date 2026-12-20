"""Cards: a short description of each agent pane, kept up to date.

A card is rebuilt from the pane's tail only when its agent has finished a turn
since the last card (its status record changed) or the pane was renamed, so a
refresh that finds nothing new reads no screens at all.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlparse

from findpane.config import Config, Host

SUMMARY_CHARS = 2000
CHROME = re.compile(r"[─-╿\s>❯]*")


@dataclass
class Card:
    """One agent pane, as findpane remembers it."""

    id: str
    host: str
    session_id: str
    session: str
    window_id: str
    block_id: str
    label: str
    title: str
    cwd: str
    app: str
    state: str
    status_at: str
    summary: str
    refreshed_at: str = ""
    summarized: bool = False
    owner_pid: int = 0

    def text(self, limit: int | None = None) -> str:
        """The card as the rankers read it, its summary cut to ``limit``."""
        where = f"{self.host} · session {self.session} · pane {self.label}"
        summary = self.summary if limit is None else self.summary[:limit]
        return (f"{where} · {self.app} · {self.cwd}\n"
                f"Title: {self.title}\n{summary}")


class Servers(Protocol):
    """Where refresh reads panes from (``findpane.rexio`` in real use)."""

    def snapshot(self, host: Host) -> list[dict]: ...

    def tails(self, host: Host, wanted: list[tuple[str, str]],
              lines: int) -> dict[str, str]: ...


Summarize = Callable[[Host, Card, str], str]


def file_url_path(url: str | None) -> str:
    """The path in a ``file://host/path`` URL (or the text itself)."""
    if not url:
        return ""
    if url.startswith("file://"):
        return unquote(urlparse(url).path)
    return url


def agent_pane(pane: dict, apps: list[str]) -> dict | None:
    """The agent a pane reports, or None when no listed agent runs there.

    A ``done`` record outlives its program, so a record whose owner is no
    longer the pane's foreground program doesn't count.

    Returns:
        ``{"app", "state", "status_at", "cwd", "owner_pid"}`` from the
        agent's record.
    """
    front = pane.get("foreground_pid")
    for rec in pane.get("records") or []:
        app = rec.get("effective_app") or rec.get("app")
        owner = (rec.get("owner") or {}).get("pid")
        # With no foreground program at all, the agent has exited too.
        if owner and owner != front:
            continue
        if app in apps:
            return {"app": app, "state": rec.get("state", ""),
                    "status_at": rec.get("updated_at", ""),
                    "cwd": file_url_path(pane.get("pwd")),
                    "owner_pid": int(owner or 0)}
    return None


def needs_refresh(pane: dict, info: dict, card: Card | None) -> bool:
    """Whether a pane's card should be rebuilt from its tail now."""
    if card is None:
        return True
    if (pane.get("title") or "") != card.title:
        return True
    # Another agent (or another run of it) took the pane.
    if (info["app"], info.get("owner_pid", 0)) != (card.app, card.owner_pid):
        return True
    # Mid-turn screens change constantly; wait for the turn to end.
    if info["state"] == "working":
        return False
    return info["status_at"] != card.status_at


def clean_tail(text: str, lines: int) -> str:
    """The last ``lines`` meaningful lines: no box drawing, no blank runs."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line and CHROME.fullmatch(line):
            continue
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out[-lines:]).strip()


class Store:
    """The cards, as one JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Card]:
        """Every card by id; empty when there is no file yet."""
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        return {c["id"]: Card(**c) for c in raw.get("cards", [])}

    def save(self, cards: dict[str, Card]) -> None:
        """Replace the file in one step, so a reader never sees half of it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"cards": [asdict(c) for c in cards.values()]}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.path)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def refresh(cfg: Config, store: Store, servers: Servers,
            summarize: Summarize | None = None) -> dict:
    """Bring every host's cards up to date.

    A host that can't be reached keeps its cards; one that answers loses the
    cards of panes it no longer has.

    Returns:
        ``{"ran": True, "hosts": {name: {"ok", "agents", "rebuilt", "error"}}}``.
    """
    cards = store.load()
    report: dict = {"ran": True, "hosts": {}}
    for host in cfg.hosts:
        rep = {"ok": True, "agents": 0, "rebuilt": 0, "error": None}
        report["hosts"][host.name] = rep
        try:
            panes = servers.snapshot(host)
        except Exception as e:  # noqa: BLE001 - one host must not stop the rest
            rep.update(ok=False, error=str(e))
            continue
        live, todo, errors, unread = set(), [], [], False
        for p in panes:
            cid = f"{host.name}/{p['block_id']}"
            if p.get("failed"):
                # Rex couldn't say what runs there: keep what we knew.
                if cid in cards:
                    live.add(cid)
                errors.append(f"{cid}: {p['failed']}")
                unread = True
                continue
            info = agent_pane(p, cfg.apps)
            if info is None:
                continue
            live.add(cid)
            rep["agents"] += 1
            old = cards.get(cid)
            if old is not None:
                # Panes keep their ids when moved, so follow them every time.
                old.session_id = p["session_id"]
                old.session = p.get("session") or ""
                old.window_id = p.get("window_id") or ""
                old.label = p.get("label") or ""
                old.cwd, old.state = info["cwd"], info["state"]
            if needs_refresh(p, info, old):
                todo.append((cid, p, info))
        for cid in [c for c, v in cards.items() if v.host == host.name]:
            if cid not in live:
                del cards[cid]
        if not todo:
            rep.update(ok=not unread, error="; ".join(errors) or None)
            continue
        try:
            got = servers.tails(host, [(p["session_id"], p["block_id"])
                                       for _, p, _ in todo], cfg.tail_lines)
        except Exception as e:  # noqa: BLE001
            rep.update(ok=False, error=str(e))
            continue
        for cid, p, info in todo:
            if not isinstance(got.get(p["block_id"]), str):
                # No screen came back: keep the old card and try again later.
                errors.append(f"{cid}: its screen couldn't be read")
                unread = True
                continue
            tail = clean_tail(got[p["block_id"]], cfg.tail_lines)
            c = Card(id=cid, host=host.name, session_id=p["session_id"],
                     session=p.get("session") or "", window_id=p.get("window_id")
                     or "", block_id=p["block_id"], label=p.get("label") or "",
                     title=p.get("title") or "", cwd=info["cwd"], app=info["app"],
                     state=info["state"], status_at=info["status_at"],
                     owner_pid=info["owner_pid"],
                     summary=tail[-SUMMARY_CHARS:], refreshed_at=_now())
            if summarize and host.summarizer and tail:
                try:
                    # Drop text that can't be written out, such as lone
                    # surrogates a model escaped into its JSON.
                    text = summarize(host, c, tail).strip().encode(
                        "utf-8", "replace").decode("utf-8")
                    if text:
                        c.summary, c.summarized = text, True
                except Exception as e:  # noqa: BLE001 - keep the tail instead
                    errors.append(f"{cid}: {e}")
            cards[cid] = c
            rep["rebuilt"] += 1
        # A pane Rex couldn't read fails the host; a summary that fell back
        # to the raw tail is only noted.
        rep.update(ok=not unread, error="; ".join(errors) or None)
    store.save(cards)
    return report
