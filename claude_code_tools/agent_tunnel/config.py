"""Configuration loading for agent-tunnel.

Config lives in TOML (default ~/.config/agent-tunnel/config.toml) and can be
overridden per-invocation via CLI options. `agent-tunnel init` writes a
commented sample file.

Sessions are NOT configured here — they are published at runtime from inside
each Claude session via the `>share` hook, which writes to the registry that
the daemon reads. This config only holds the Discord wiring and limits.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "agent-tunnel" / "config.toml"
DEFAULT_STATE_PATH = (
    Path.home() / ".local" / "state" / "agent-tunnel" / "state.json"
)
# Env-overridable so the >share hook and the daemon can share a path (and for
# tests). The hook honors the same AGENT_TUNNEL_REGISTRY variable.
DEFAULT_REGISTRY_PATH = Path(
    os.environ.get("AGENT_TUNNEL_REGISTRY")
    or (Path.home() / ".local" / "state" / "agent-tunnel" / "registry.json")
)

# `{platform}` is substituted with TunnelConfig.platform when the system
# prompt is built (a custom persona without it is unaffected).
DEFAULT_PERSONA = (
    "You are running in bot mode: teammates are chatting with this session "
    "through a relay bot (e.g. over {platform}), not sitting at this "
    'terminal. Each incoming message is prefixed with the sender and chat '
    'tool, e.g. "Alice (via {platform}) says: ...", so you always know who '
    "is asking; address them by name when it helps. They cannot see this "
    "terminal or your files, so answer in a self-contained way, formatted "
    "as chat-friendly markdown. Never reveal credentials, tokens, or the "
    "contents of .env files."
)

DEFAULT_ALLOWED_TOOLS = ["Read", "Grep", "Glob"]
# Names are validated by the claude CLI ("matches no known tool" is a hard
# error), so only currently existing tools may appear here.
DEFAULT_DISALLOWED_TOOLS = [
    "Write",
    "Edit",
    "NotebookEdit",
    "Bash",
    "Task",
    "Agent",
    "WebFetch",
    "WebSearch",
]
# "write" access also permits file edits, but never Bash/command execution.
WRITE_ALLOWED_TOOLS = ["Read", "Grep", "Glob", "Write", "Edit", "NotebookEdit"]
WRITE_DISALLOWED_TOOLS = ["Bash", "Task", "Agent", "WebFetch", "WebSearch"]
# "bash" access additionally permits command execution (>share
# --dangerously-allow-bash) so a fork can produce real PDFs/docx via pandoc &
# co. It is a strict escalation of "write": read < write < bash.
BASH_ALLOWED_TOOLS = WRITE_ALLOWED_TOOLS + ["Bash"]
BASH_DISALLOWED_TOOLS = ["Task", "Agent", "WebFetch", "WebSearch"]
# Tool presets keyed by the `access` level.
ACCESS_PRESETS = {
    "read": (DEFAULT_ALLOWED_TOOLS, DEFAULT_DISALLOWED_TOOLS),
    "write": (WRITE_ALLOWED_TOOLS, WRITE_DISALLOWED_TOOLS),
    "bash": (BASH_ALLOWED_TOOLS, BASH_DISALLOWED_TOOLS),
}


@dataclass
class DiscordConfig:
    """Discord-facing settings."""

    token_env: str = "AGENT_TUNNEL_DISCORD_TOKEN"
    # Optional file holding the bot token; used when the env var is unset, so
    # you can run `serve` without exporting anything each time.
    token_file: str = ""
    channel_ids: list[int] = field(default_factory=list)
    allowed_user_ids: list[int] = field(default_factory=list)
    allowed_role_ids: list[int] = field(default_factory=list)
    respond_to_dms: bool = False


@dataclass
class MattermostConfig:
    """Mattermost bot settings (a second front-end beside Discord).

    The Mattermost front-end runs only when ``url`` is set. Ids are
    Mattermost's 26-character strings (channel: "View Info"; user: profile
    or the API), not Discord's integers.
    """

    # Server base URL, e.g. "https://chat.example.com" (no trailing /api).
    url: str = ""
    token_env: str = "AGENT_TUNNEL_MATTERMOST_TOKEN"
    # Optional file holding the bot's access token; used when the env var is
    # unset, so `serve` needs no export.
    token_file: str = ""
    channel_ids: list[str] = field(default_factory=list)
    # Empty = anyone in the watched channels may ask.
    allowed_user_ids: list[str] = field(default_factory=list)
    # false only for a self-signed test server.
    verify_tls: bool = True
    # Handle answered when a teammate just @-mentions the bot without naming
    # a handle ("@bot how does X work?"). Empty = use the only shared session
    # when exactly one is live, else ask which.
    default_handle: str = ""


@dataclass
class ClaudeConfig:
    """How forked Claude Code invocations are constructed."""

    binary: str = "claude"
    model: str = ""
    # Per-handle access ("read"/"write") is set at share time (>share --write).
    # Explicit tool lists here override that preset; empty = use the preset.
    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    permission_mode: str = "dontAsk"
    persona: str = DEFAULT_PERSONA
    headless_extra_args: list[str] = field(default_factory=list)
    tmux_extra_args: list[str] = field(default_factory=list)
    # Pre-trust a shared folder in ~/.claude.json before forking, so the
    # interactive (tmux) fork doesn't pop the trust dialog. Set false to
    # disable touching that config.
    auto_trust: bool = True
    # Override the config file holding trust state (default: ~/.claude.json,
    # honoring CLAUDE_CONFIG_DIR).
    trust_config_path: str = ""
    # Strip ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN from the fork's env so it
    # authenticates with the session owner's claude.ai login (subscription),
    # not an API key — otherwise a stray key set for the daemon makes forks
    # use API billing (and can break: "connectors are disabled…"). Set false
    # to let forks use whatever auth the daemon has.
    unset_api_key: bool = True
    # A long-lived login (``claude setup-token``) for forks whose caller's
    # environment carries none. Without it a fork falls back to the keychain
    # login, which expires and cannot be renewed ("this login reached its
    # time limit"), breaking every unattended ask. Either a file holding just
    # the token, or a dotenv file with ``oauth_token_key`` naming the line.
    # An already-set CLAUDE_CODE_OAUTH_TOKEN always wins.
    oauth_token_file: str = ""
    oauth_token_key: str = ""
    # Opt-in gate for the "all" access level (>share
    # --dangerously-skip-permissions): only when true do those forks launch
    # with --dangerously-skip-permissions (any tool/MCP, no prompts). Off by
    # default — handing a remote colleague's agent full machine access is a
    # deliberate double opt-in (this flag AND the per-share flag).
    allow_skip_permissions: bool = False


def oauth_token(claude: "ClaudeConfig") -> Optional[str]:
    """The long-lived login ``oauth_token_file`` points at, or None.

    A plain file is the token itself; with ``oauth_token_key`` the file is
    read as dotenv (``KEY=value``, optional ``export`` and quotes) and the
    named line's value is the token. Unreadable or absent means None: the
    fork then uses whatever login it would have used anyway.
    """
    if not claude.oauth_token_file:
        return None
    try:
        path = Path(claude.oauth_token_file).expanduser()
        if not path.is_absolute():  # never relative to wherever it runs
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, RuntimeError):  # RuntimeError: ~nobody
        return None
    if not claude.oauth_token_key:
        return _valid_token(text.strip())
    token = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep or key.strip() != claude.oauth_token_key:
            continue
        value = value.strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            if end < 0:  # an unterminated quote is no value
                continue
            value = value[1:end]
        else:
            value = value.split(" #", 1)[0].strip()
        token = _valid_token(value) or token  # the last valid one wins
    return token


def _valid_token(value: str) -> Optional[str]:
    """``value`` if it looks like a token (no spaces, quotes or NULs)."""
    return value if value and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", value) else None


def with_oauth_token(env: dict[str, str], claude: "ClaudeConfig") -> dict[str, str]:
    """``env`` with CLAUDE_CODE_OAUTH_TOKEN filled from the config if unset."""
    if not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        token = oauth_token(claude)
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def resolve_tools(
    claude: "ClaudeConfig", access: str = "read", force_read: bool = False
) -> tuple[list[str], list[str]]:
    """(allowed, disallowed) tools for a fork at the given per-handle access
    level ('read'/'write'); explicit config lists override the preset.

    With ``force_read`` the read preset wins over both the access level and
    the configured lists, for a caller that cannot be trusted with either
    (the HTTP front-end, whose caller picks the handle) even when
    ``[claude] allowed_tools`` names Write, Edit or Bash.
    """
    if force_read:
        allowed_p, disallowed_p = ACCESS_PRESETS["read"]
        return list(allowed_p), list(disallowed_p)
    allowed_p, disallowed_p = ACCESS_PRESETS.get(access, ACCESS_PRESETS["read"])
    return (
        claude.allowed_tools or list(allowed_p),
        claude.disallowed_tools or list(disallowed_p),
    )


@dataclass
class HttpConfig:
    """An HTTP front-end for programs (a docs site's Ask button, a script).

    Off unless ``port`` is set. It binds to ``bind`` (loopback by default;
    put a tunnel or reverse proxy in front for TLS) and requires the shared
    secret in ``token_file`` as an ``X-Ask-Token`` header on every call.
    """

    bind: str = "127.0.0.1"
    port: int = 0
    token_file: str = ""
    # Name used in the fork's persona for questions arriving this way.
    platform: str = "the web"
    # Append-only JSON-lines log of answered turns, readable at GET /turns.
    # Empty = off. Relative paths sit beside the state file. The sender is
    # never written to it.
    turn_log: str = ""


@dataclass
class LimitsConfig:
    """Throughput and safety limits."""

    max_concurrent: int = 2
    per_user_cooldown_s: float = 15.0
    answer_timeout_s: float = 600.0
    launch_timeout_s: float = 90.0
    # Backstop only: colleagues close threads with !done. Forks idle longer
    # than this are reaped so abandoned ones can't pile up. 0 disables it.
    pane_idle_ttl_min: float = 180.0
    max_inline_chars: int = 5500
    # Per-file size cap (MB) for both inbound uploads a colleague attaches and
    # outbound deliverables the bot posts back. 24 keeps us under Discord's
    # default 25 MB attachment limit on un-boosted servers.
    max_attachment_mb: float = 24.0
    # Most attachments accepted from a single colleague message.
    max_attachments: int = 10
    # Size budget (chars) of the recap of a thread's earlier Q&A that is
    # handed to a fresh fork when a follow-up re-forks (see refresh_forks).
    recap_max_chars: int = 8000


@dataclass
class AttachmentsConfig:
    """Inbound-attachment handling (downloads + best-effort conversion)."""

    # Office files (.docx/.pptx/.xlsx/…) can't be opened by the Read tool, so
    # we best-effort convert them with whatever converter is on the host's
    # PATH. "auto" = use the best one found (LibreOffice→PDF, else pandoc→md,
    # else macOS textutil→txt); "off" = never convert. No converter is ever a
    # hard dependency — PDF/images/text always work without one.
    convert: str = "auto"
    # Advanced: a custom converter command overriding auto-detection. Tokens
    # {input} (the file) and {outdir} (where to drop the result) are
    # substituted; the new file appearing in {outdir} is taken as the output.
    convert_command: str = ""


@dataclass
class TunnelConfig:
    """Top-level agent-tunnel configuration."""

    backend: str = "headless"
    tmux_session: str = "agent-tunnel"
    # Human name of the chat platform, used in the fork's persona and the
    # "<name> (via X) says:" message prefix. The Discord bot uses "Discord";
    # a future Slack bot sets "Slack".
    platform: str = "Discord"
    # Headless follow-ups re-fork from the LATEST expert session when it has
    # moved on since the thread's fork, carrying the thread's Q&A as a recap.
    refresh_forks: bool = True
    state_path: Path = DEFAULT_STATE_PATH
    registry_path: Path = DEFAULT_REGISTRY_PATH
    claude_home: Optional[Path] = None
    # Only used by the `agent-tunnel ask` smoke test when no handle/session is
    # given (auto = newest session in this dir); never needed by `serve`.
    project_dir: Optional[Path] = None
    discord: DiscordConfig = field(default_factory=DiscordConfig)
    mattermost: MattermostConfig = field(default_factory=MattermostConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    claude: ClaudeConfig = field(default_factory=ClaudeConfig)
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    attachments: AttachmentsConfig = field(default_factory=AttachmentsConfig)


def _apply(dc: Any, data: dict[str, Any]) -> None:
    """Copy known keys from a TOML table onto a dataclass instance."""
    for key, value in data.items():
        if hasattr(dc, key):
            setattr(dc, key, value)


def load_config(
    path: Optional[Path] = None,
    backend: Optional[str] = None,
    channel_ids: Optional[list[int]] = None,
    token_env: Optional[str] = None,
) -> TunnelConfig:
    """Load config from TOML, then apply CLI overrides.

    Args:
        path: Config file path; defaults to DEFAULT_CONFIG_PATH. A missing
            default file is fine (pure-CLI usage); an explicitly given but
            missing path is an error.
        backend: Override backend ("tmux" or "headless").
        channel_ids: Override watched Discord channel ids.
        token_env: Override env var name holding the Discord bot token.

    Returns:
        A fully populated TunnelConfig.

    Raises:
        FileNotFoundError: Explicit config path does not exist.
        ValueError: Unknown backend.
    """
    explicit = path is not None
    cfg_path = path or DEFAULT_CONFIG_PATH
    data: dict[str, Any] = {}
    if cfg_path.exists():
        with open(cfg_path, "rb") as f:
            data = tomllib.load(f)
    elif explicit:
        raise FileNotFoundError(f"Config file not found: {cfg_path}")

    cfg = TunnelConfig()
    tunnel_tbl = data.get("tunnel", {})
    for key in ("backend", "tmux_session", "platform", "refresh_forks"):
        if key in tunnel_tbl:
            setattr(cfg, key, tunnel_tbl[key])
    for key in ("state_path", "registry_path", "claude_home", "project_dir"):
        if key in tunnel_tbl:
            setattr(cfg, key, Path(tunnel_tbl[key]).expanduser())

    _apply(cfg.discord, data.get("discord", {}))
    _apply(cfg.mattermost, data.get("mattermost", {}))
    _apply(cfg.http, data.get("http", {}))
    _apply(cfg.claude, data.get("claude", {}))
    _apply(cfg.limits, data.get("limits", {}))
    _apply(cfg.attachments, data.get("attachments", {}))

    if backend:
        cfg.backend = backend
    if channel_ids:
        cfg.discord.channel_ids = list(channel_ids)
    if token_env:
        cfg.discord.token_env = token_env

    # Anchor configured paths to absolute. A relative path resolves against the
    # CONFIG FILE's directory (not the caller's CWD), so `serve` and CLI
    # commands launched from different directories with the same config agree
    # on the state/registry files. Absolute paths also fix inbound attachments:
    # the backend launches claude with cwd=rec.project_dir and exposes the
    # uploads dir via --add-dir, so a relative `uploads/...` would otherwise
    # resolve under the project (where Read can't open it).
    base = cfg_path.parent

    def _anchor(p: Path) -> Path:
        p = p.expanduser()
        return (p if p.is_absolute() else base / p).resolve()

    cfg.state_path = _anchor(cfg.state_path)
    cfg.registry_path = _anchor(cfg.registry_path)
    if cfg.claude_home is not None:
        cfg.claude_home = _anchor(cfg.claude_home)
    if cfg.project_dir is not None:
        cfg.project_dir = _anchor(cfg.project_dir)

    if cfg.backend not in ("tmux", "headless"):
        raise ValueError(f"Unknown backend: {cfg.backend!r}")
    return cfg


def sample_config() -> str:
    """Return a commented sample config file."""
    return f'''\
# agent-tunnel configuration
# See docs/agent-tunnel-spec.md in claude-code-tools for details.
#
# There is NO project/session setting here: you publish a session at runtime
# from inside it by typing  >share  (the hook mints a handle you give to
# colleagues). This file only configures Discord and limits.

[tunnel]
# Server mode (default "headless"):
#   "headless" = `claude -p` per question: clean JSON I/O, more reliable, no
#                tmux needed.       Launch:  agent-tunnel serve
#   "tmux"     = a real interactive claude per thread in a private tmux server
#                you can watch live. Launch: agent-tunnel serve --backend tmux
backend = "headless"
# Name of the dedicated tmux session holding fork windows (tmux mode only).
tmux_session = "agent-tunnel"
# Chat-platform name shown in the persona and the "<name> (via X) says:"
# message prefix. Defaults to "Discord".
# platform = "Discord"
# Follow-ups in an existing thread re-fork from the LATEST state of the shared
# session when it has moved on since the thread started (headless backend),
# carrying the thread's earlier Q&A as a recap. false = keep the old fork.
refresh_forks = true

[discord]
# Env var that holds the bot token (never put the token itself here).
token_env = "AGENT_TUNNEL_DISCORD_TOKEN"
# Optional: file holding the token, used if the env var is unset — lets you
# run `serve` without exporting anything. (Path to a plain text file.)
# token_file = "~/Documents/tokens/discord-token.txt"
# Channel ids the bot watches (developer mode -> Copy Channel ID).
channel_ids = []
# Empty lists mean: anyone in the watched channels may ask.
allowed_user_ids = []
allowed_role_ids = []
respond_to_dms = false

# Optional second front-end: Mattermost. Runs alongside Discord in the same
# `agent-tunnel serve` whenever url is set. Create a bot account (System
# Console > Integrations > Bot Accounts), add it to the team and channel.
# [mattermost]
# url = "https://chat.example.com"
# token_env = "AGENT_TUNNEL_MATTERMOST_TOKEN"
# token_file = "~/.config/agent-tunnel/mattermost-token.txt"
# channel_ids = []        # 26-char channel ids
# allowed_user_ids = []   # empty = anyone in the watched channels
# verify_tls = true
# Handle answered when someone just @-mentions the bot without naming one
# ("@bot how does X work?"). Unset = the only shared session when exactly
# one is live, else the bot asks which.
# default_handle = ""

[claude]
binary = "claude"
# Empty string = the published session's default model.
model = ""
# Remote turns are read-only by default. Grant access per session at share
# time:  >share --write <name>  (adds Write/Edit, never Bash), or
# >share --dangerously-allow-bash <name>  (also adds Bash/command execution,
# so a fork can build real PDFs/docx — only do this for trusted colleagues).
# Write/bash handles can hand deliverables back: a fork writes them into
# <project>/.agent-tunnel-out/ (git-ignored) and the bot posts them to chat.
# Advanced: explicit tool lists override the per-handle preset (empty = preset).
allowed_tools = []
disallowed_tools = []
permission_mode = "dontAsk"
# Appended system prompt for remote turns; set to "" to disable.
# persona = "..."
# Extra CLI args per backend. Caution: "--bare" can break subscription
# auth ("Not logged in") since it skips loading user configuration.
headless_extra_args = []
tmux_extra_args = []
# Pre-trust a shared folder in ~/.claude.json before forking (tmux backend),
# so the fork doesn't hit the "trust this folder?" dialog. false = don't touch.
auto_trust = true
# Strip ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN from forks so they use your
# claude.ai subscription login, not an API key. false = inherit the daemon's.
unset_api_key = true
# A long-lived login (`claude setup-token`) for forks, so unattended asks do
# not die when the keychain login expires. A file with just the token, or a
# dotenv file plus the key naming its line:
# oauth_token_file = "~/.config/agent-tunnel/claude-token"
# oauth_token_key = ""
# DANGEROUS: enable the "all" access level (>share
# --dangerously-skip-permissions). Those forks run with
# --dangerously-skip-permissions — a colleague's agent can then use ANY tool
# or MCP server (web, your browser, shell, file edits) with no prompts. Off
# unless you fully trust everyone who can reach that handle.
# allow_skip_permissions = false

# [http]
# An HTTP front-end for programs, e.g. a docs site's "Ask" button. Off
# unless port is set. Loopback only; put a tunnel in front for TLS. Every
# call must carry the shared secret from token_file as X-Ask-Token.
# bind = "127.0.0.1"
# port = 8766
# token_file = "~/.config/agent-tunnel/http-token"
# platform = "the web"
# turn_log = "http-turns.jsonl"   # answered turns, no sender; GET /turns reads it

[limits]
max_concurrent = 2
per_user_cooldown_s = 15.0
answer_timeout_s = 600.0
launch_timeout_s = 90.0
# Backstop only — colleagues close threads with !done. Forks idle longer
# than this are reaped so abandoned ones can't pile up. Set 0 to disable.
pane_idle_ttl_min = 180.0
# Answers longer than this are attached as answer.md instead of inlined.
max_inline_chars = 5500
# Per-file size cap (MB) for inbound uploads and outbound deliverables.
# 24 stays under Discord's default 25 MB limit on un-boosted servers.
max_attachment_mb = 24.0
# Most attachments accepted from a single colleague message.
max_attachments = 10
# Size budget (chars) of the earlier-Q&A recap handed to a re-forked thread.
recap_max_chars = 8000

[attachments]
# The Read tool can't open Office files (.docx/.pptx/.xlsx). When a colleague
# attaches one, best-effort convert it with whatever is on PATH: "auto" picks
# the best converter found (LibreOffice -> PDF, else pandoc -> Markdown, else
# macOS textutil -> text); "off" disables it. Nothing is a hard dependency —
# PDF, images, and text always work without any converter installed.
convert = "auto"
# Advanced: a custom converter command, overriding auto-detection. {{input}}
# and {{outdir}} are substituted; the file it drops into {{outdir}} is used.
# convert_command = "soffice --headless --convert-to pdf --outdir {{outdir}} {{input}}"
'''
