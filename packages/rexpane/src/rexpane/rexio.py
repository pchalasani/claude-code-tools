"""Talking to Rex servers: one Lua script per question, locally or over SSH.

Everything here only reads, except ``focus``, which moves a session's focus to
a pane (what clicking the pane would do).
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from importlib.resources import files

from rexpane.config import Host


class RexError(RuntimeError):
    """A Rex server couldn't be asked, or gave no usable answer."""


def lua_source(name: str) -> str:
    """The text of one of the package's Lua scripts."""
    return (files("rexpane") / "lua" / f"{name}.lua").read_text()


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
            "local window\n"
            "local got, lerr = rex.call('session.list_blocks',"
            " { session_id = a.session_id })\n"
            "if not got then error('session.list_blocks: ' .. tostring(lerr), 0)"
            " end\n"
            "for _, b in ipairs(got.blocks or {}) do\n"
            "  if b.block_id == a.block_id then window = b.window_id end\n"
            "end\n"
            "if not window then error('the pane is not in a tab', 0) end\n"
            "print(rex.json.encode({ ran = true, window_id = window }))\n")
    return str(run_lua(host, code).get("window_id") or "")


SHOW_LUA = """
local found
for _, c in ipairs((rex.call('client.list', {}) or {}).clients or {}) do
  local info = c.info or {}
  if info.kind == 'app' and info.label == a.app
      and c.connection_state == 'connected' then
    if found then error('two connected Rex apps are called ' .. a.app, 0) end
    found = c.client_id
  end
end
if not found then
  error('the Rex app ' .. a.app .. ' is not connected to this host', 0)
end
local _, err = rex.call('client.perform', { client_id = found,
  action = 'session.select', timeout_ms = 5000,
  args = { session_id = a.session_id, window_id = a.window_id } })
if err then
  error('the Rex app could not switch (is Remote Control on in its settings?): '
    .. tostring(err), 0)
end
print(rex.json.encode({ ran = true }))
"""


def show(host: Host, app: str, session_id: str, window_id: str) -> None:
    """Switch the Rex app named ``app`` to a tab of one of ``host``'s sessions.

    An app's own config file can't do this: its ``session.select`` only finds
    sessions of the app's own machine. The host the session is on can ask.

    Args:
        host: The host the session is on; the app must be connected to it.
        app: The app's label, as ``rex client ls`` shows it.
        session_id: The session to show.
        window_id: The tab to show.

    Raises:
        RexError: If no single such app is connected, or it doesn't switch.
    """
    a = lua_value({"app": app, "session_id": session_id, "window_id": window_id})
    run_lua(host, f"local a = {a}\n" + SHOW_LUA)


def lua_string(text: str) -> str:
    """A Lua string literal holding ``text`` byte for byte (UTF-8 kept)."""
    level = ""
    while f"]{level}]" in text or text.endswith("]" + level):
        level += "="
    # A newline right after the opening bracket would be dropped by Lua.
    return f"[{level}[\n{text}]{level}]"


TYPE_LUA = """
rex.call('session.attach', { session_id = a.session_id })
local function call(method, args)
  local r, err = rex.call('block.method', { session_id = a.session_id,
    block_id = a.block_id, method = method, args = args or {} })
  if r == nil then error(method .. ': ' .. tostring(err), 0) end
  return r
end
-- Type only while the agent the card is about is still in front: after it
-- exits, the pane may hold a shell, an editor or another agent instead.
local front = (call('process').foreground or {}).pid
local here = false
for _, rec in ipairs(call('program_status').records or {}) do
  local app = rec.effective_app or rec.app
  local owner = (rec.owner or {}).pid
  if app == a.app and front and owner == front
      and (a.pid == 0 or a.pid == front) then
    here = true
  end
end
if not here then error('the agent is no longer running in that pane', 0) end
call('write', { data = a.text })
print(rex.json.encode({ ran = true }))
"""


def type_text(host: Host, session_id: str, block_id: str, text: str,
              app: str, pid: int = 0) -> None:
    """Type ``text`` into a pane's prompt without pressing Return.

    Line breaks become spaces, so the text can't submit itself; other
    spacing is kept. Nothing is typed unless ``app`` is the pane's
    foreground program, and, when ``pid`` is given, that very process.

    Raises:
        RexError: If the agent isn't in front any more, or Rex fails.
    """
    flat = re.sub(r"[\r\n]+", " ", text)
    a = lua_value({"session_id": session_id, "block_id": block_id,
                   "text": flat, "app": app, "pid": int(pid)})
    run_lua(host, f"local a = {a}\n" + TYPE_LUA)


class Live:
    """The real Rex servers, as ``rexpane.cards.refresh`` reads them."""

    def snapshot(self, host: Host) -> list[dict]:
        """See ``snapshot``."""
        return snapshot(host)

    def tails(self, host: Host, wanted: list[tuple[str, str]],
              lines: int) -> dict[str, str]:
        """See ``tails``."""
        return tails(host, wanted, lines)
