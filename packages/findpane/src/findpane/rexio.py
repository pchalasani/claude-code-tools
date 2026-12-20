"""Talking to Rex servers: one Lua script per question, locally or over SSH.

Everything here only reads, except ``focus``, which moves a session's focus to
a pane (what clicking the pane would do).
"""

from __future__ import annotations

import json
import shlex
import subprocess
from importlib.resources import files

from findpane.config import Host


class RexError(RuntimeError):
    """A Rex server couldn't be asked, or gave no usable answer."""


def lua_source(name: str) -> str:
    """The text of one of the package's Lua scripts."""
    return (files("findpane") / "lua" / f"{name}.lua").read_text()


def argv_for(host: Host, code: str) -> list[str]:
    """The command that runs Lua ``code`` against ``host``'s Rex server."""
    cmd = [host.rex, "do", "-e", code]
    if not host.ssh:
        return cmd
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host.ssh,
            shlex.join(cmd)]


def run_lua(host: Host, code: str, timeout: float = 30) -> dict:
    """Run a Lua script that prints one JSON object with ``"ran": true``.

    Raises:
        RexError: If the command fails, times out, or prints no such object.
    """
    try:
        r = subprocess.run(argv_for(host, code), capture_output=True, text=True,
                           timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RexError(f"{host.name}: {e}") from e
    if r.returncode:
        why = (r.stderr.strip() or r.stdout.strip()).splitlines()
        raise RexError(f"{host.name}: {why[-1] if why else f'exit {r.returncode}'}")
    for line in reversed(r.stdout.splitlines()):
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("ran") is True:
                return data
    raise RexError(f"{host.name}: the Rex script printed no result")


def lua_value(value: object) -> str:
    """A Lua expression for a JSON-compatible value (decoded by Rex)."""
    text = json.dumps(value)
    # A long bracket string can't be closed by the JSON text itself.
    level = "=" * 4
    while f"]{level}]" in text:
        level += "="
    return f"rex.json.decode([{level}[{text}]{level}])"


def snapshot(host: Host) -> list[dict]:
    """Every terminal pane on ``host`` with its title, folder and status.

    A pane whose status couldn't be read has ``failed`` set to the reason.
    """
    data = run_lua(host, lua_source("snapshot"))
    panes = data.get("panes")
    if panes == {}:
        return []  # an empty Lua table encodes as {}
    if not isinstance(panes, list):
        raise RexError(f"{host.name}: the snapshot had no list of panes")
    return panes


def tails(host: Host, wanted: list[tuple[str, str]], lines: int) -> dict[str, str]:
    """The last ``lines`` lines of each (session_id, block_id) pane, by block."""
    if not wanted:
        return {}
    want = [{"session_id": s, "block_id": b} for s, b in wanted]
    code = (f"local WANT = {lua_value(want)}\nlocal LINES = {int(lines)}\n"
            + lua_source("tails"))
    got = run_lua(host, code, timeout=60).get("tails")
    return got if isinstance(got, dict) else {}


def focus(host: Host, session_id: str, block_id: str) -> str:
    """Give ``block_id`` the focus in its session, and make its tab active.

    Returns:
        The id of the tab (window) the pane is in now.
    """
    args = lua_value({"session_id": session_id, "block_id": block_id})
    code = (f"local a = {args}\n"
            "rex.call('session.attach', { session_id = a.session_id })\n"
            "local _, err = rex.call('session.focus_block', a)\n"
            "if err then error(err, 0) end\n"
            "local window = ''\n"
            "local got = rex.call('session.list_blocks',"
            " { session_id = a.session_id }) or {}\n"
            "for _, b in ipairs(got.blocks or {}) do\n"
            "  if b.block_id == a.block_id then window = b.window_id or '' end\n"
            "end\n"
            "print(rex.json.encode({ ran = true, window_id = window }))\n")
    return str(run_lua(host, code).get("window_id") or "")


def type_text(host: Host, session_id: str, block_id: str, text: str) -> None:
    """Type ``text`` into a pane's prompt without pressing Return.

    Line breaks become spaces, so the text can't submit itself.
    """
    flat = " ".join(text.split())
    args = lua_value({"session_id": session_id, "block_id": block_id,
                      "method": "write", "args": {"data": flat}})
    code = (f"local a = {args}\n"
            "rex.call('session.attach', { session_id = a.session_id })\n"
            "local _, err = rex.call('block.method', a)\n"
            "if err then error(err, 0) end\n"
            "print(rex.json.encode({ ran = true }))\n")
    run_lua(host, code)


class Live:
    """The real Rex servers, as ``findpane.cards.refresh`` reads them."""

    def snapshot(self, host: Host) -> list[dict]:
        """See ``snapshot``."""
        return snapshot(host)

    def tails(self, host: Host, wanted: list[tuple[str, str]],
              lines: int) -> dict[str, str]:
        """See ``tails``."""
        return tails(host, wanted, lines)
