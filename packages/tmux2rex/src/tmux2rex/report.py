"""``tmux2rex report``: a local HTML page to check an archive before building.

The page shows every pane: what runs there, the command that will wait at
its prompt, and its saved tail. It embeds scrollback, so keep it local.
"""

from __future__ import annotations

import html
import socket
from collections import defaultdict
from pathlib import Path

from tmux2rex.build import pending_command

CSS = """
:root { --bg:#ffffff; --card:#f4f4f6; --fg:#1d1d22; --dim:#6b6b76; --line:#dcdce2;
  --claude:#c2410c; --codex:#1d4ed8; --pi:#7e22ce; --other:#15803d; --shell:#6b7280;
  --warn:#b91c1c; --pre:#fafafa; }
@media (prefers-color-scheme: dark) { :root { --bg:#1e1e2e; --card:#262637;
  --fg:#cdd6f4; --dim:#9399b2; --line:#3a3a50; --claude:#fab387; --codex:#89b4fa;
  --pi:#cba6f7;
  --other:#a6e3a1; --shell:#9399b2; --warn:#f38ba8; --pre:#11111b; } }
body { background:var(--bg); color:var(--fg); margin:0 auto; max-width:1200px;
  padding:16px; font:14px/1.45 -apple-system, system-ui, sans-serif; }
h1 { font-size:22px; } h2 { margin-top:32px; border-bottom:1px solid var(--line); }
h3 { color:var(--dim); font-weight:500; font-size:14px; }
table { border-collapse:collapse; width:100%; margin-bottom:12px; }
td, th { text-align:left; padding:4px 8px; border-bottom:1px solid var(--line);
  vertical-align:top; }
code, pre { font:12px/1.35 ui-monospace, Menlo, monospace; }
.card { background:var(--card); border-radius:8px; padding:10px 12px; margin:8px 0; }
.tag { display:inline-block; padding:1px 8px; border-radius:10px; font-size:12px;
  color:var(--bg); font-weight:600; }
.claude { background:var(--claude); } .codex { background:var(--codex); }
.pi { background:var(--pi); }
.other { background:var(--other); } .shell { background:var(--shell); }
.queued { color:var(--claude); word-break:break-all; } .warn { color:var(--warn); }
pre { background:var(--pre); padding:8px; border-radius:6px; overflow-x:auto;
  max-height:480px; white-space:pre; }
summary { cursor:pointer; color:var(--dim); } .dim { color:var(--dim); }
"""


def kind(e: dict) -> tuple[str, str]:
    """(css class, label) for what a pane holds."""
    if e.get("agent"):
        return e["agent"], e["agent"].title()
    if e.get("processes"):
        return "other", "Program"
    if e.get("from_scrollback"):
        return "shell", "Exited session"
    if e.get("prompt_only"):
        return "shell", "Empty shell"
    return "shell", "Shell"


def pane_card(e: dict) -> str:
    """HTML for one pane."""
    cls, label = kind(e)
    rows = [
        f"<b>Pane {e['pane_index']}</b> <span class='tag {cls}'>{label}</span>"
        f" <span class='dim'>{e['pane_width']}×{e['pane_height']}</span>",
        f"<div>folder: <code>{html.escape(e['pane_current_path'])}</code></div>",
    ]
    if e.get("agent") or e.get("from_scrollback"):
        rows.append(
            f"<div>session: <b>{html.escape(str(e.get('name') or '(no name)'))}"
            f"</b> · id <code>{html.escape(str(e.get('session_id') or '-'))}</code>"
            f"{' · ' + html.escape(e['match']) if e.get('match') else ''}</div>"
        )
    if e.get("error"):
        rows.append(f"<div class=warn>not resumable: {html.escape(e['error'])}</div>")
    if e.get("nested_agents"):
        rows.append(
            f"<div class=dim>{len(e['nested_agents'])} nested agent process(es) "
            "(workers of this one) are not resumed separately</div>"
        )
    if cmd := pending_command(e):
        rows.append(
            f"<div>queued at the prompt: <code class=queued>"
            f"{html.escape(cmd)}</code></div>"
        )
    if e.get("prompt_only"):
        rows.append(
            "<div class=dim>Only empty prompts: nothing is replayed, the "
            "folder is kept.</div>"
        )
    else:
        tail = html.escape("\n".join(e.get("tail_plain", [])))
        rows.append(
            f"<details><summary>last {len(e.get('tail_plain', []))} lines "
            f"(of {e['scrollback_lines']} in scrollback)</summary>"
            f"<pre>{tail}</pre></details>"
        )
    return "<div class='card'>" + "".join(rows) + "</div>"


def report(archive: Path, entries: list[dict]) -> Path:
    """Write ``archive/report.html`` and return its path."""
    by_sess: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    counts: dict[str, int] = defaultdict(int)
    for e in entries:
        by_sess[e["session_name"]][e["window_index"]].append(e)
        counts[kind(e)[1]] += 1
    host = html.escape(socket.gethostname().split(".")[0])
    out = [
        "<!doctype html><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width, initial-scale=1'>"
        f"<title>tmux2rex report</title><style>{CSS}</style>"
        f"<h1>tmux sessions on {host}</h1>",
        f"<p class=dim>{len(by_sess)} sessions · {len(entries)} panes · "
        + " · ".join(f"{v} {k.lower()}" for k, v in counts.items())
        + f"<br>Archive: <code>{html.escape(str(archive.resolve()))}</code></p>",
        "<table><tr><th>Session</th><th>Window</th><th>Pane</th><th>What</th>"
        "<th>Name / command</th></tr>",
    ]
    for s, wins in by_sess.items():
        for w, panes in wins.items():
            for e in panes:
                cls, label = kind(e)
                what = e.get("name") or (
                    e["processes"][0][:70]
                    if e.get("processes")
                    else e["pane_current_path"].replace(str(Path.home()), "~")
                )
                out.append(
                    f"<tr><td>{html.escape(s)}</td><td>{w} "
                    f"{html.escape(e['window_name'])}</td><td>{e['pane_index']}"
                    f"</td><td><span class='tag {cls}'>{label}</span></td>"
                    f"<td>{html.escape(str(what))}</td></tr>"
                )
    out.append("</table>")
    for s, wins in by_sess.items():
        out.append(f"<h2>{html.escape(s)}</h2>")
        for w, panes in wins.items():
            out.append(
                f"<h3>Window {w} · {html.escape(panes[0]['window_name'])} · "
                f"{len(panes)} panes</h3>"
            )
            out.extend(pane_card(e) for e in panes)
    path = archive / "report.html"
    path.write_text("\n".join(out))
    return path
