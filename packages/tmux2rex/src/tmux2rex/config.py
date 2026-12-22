"""Optional per-machine settings, read from ~/.config/tmux2rex/config.toml.

Everything has a default, so the file is only needed for accounts that
are resumed with a wrapper command::

    tail_lines = 100                 # scrollback lines replayed per pane
    # First message for each Claude Code / Codex / Pi session rexsnap resumes;
    # "" sends none.
    restore_prompt = "You were resumed after a crash. ..."

    [accounts]                       # home -> command that resumes in it
    "~/.claude-work" = "claude-work"
    "~/.codex-work" = "codex-work"

    [scrollback]                     # for exited sessions found in scrollback
    claude = "claude"                # command for "claude --resume NAME" hints
    codex = "codex"
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path("~/.config/tmux2rex/config.toml")
DEFAULT_PROMPT = (
    "Rex restored this terminal after a crash or restart, and you were just "
    "resumed. Restart any background processes, monitors, watchers or GitHub "
    "PR watches you had running, say in one line what you restarted (or that "
    "nothing was running), then wait for me."
)
# Typed into a terminal, these act as keys (Return, Ctrl-U) even in quotes.
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class Config:
    """Settings for scan and build.

    Attributes:
        tail_lines: Scrollback lines replayed in each rebuilt pane.
        accounts: Agent home directory (absolute) -> command to resume with.
        scrollback: Agent ("claude" or "codex") -> command used for resume
            hints printed in a pane's scrollback by an exited session.
        restore_prompt: First message for each Claude Code, Codex or Pi session
            that ``rexsnap restore`` resumes; empty sends none.
    """

    tail_lines: int = 100
    accounts: dict[str, str] = field(default_factory=dict)
    scrollback: dict[str, str] = field(
        default_factory=lambda: {"claude": "claude", "codex": "codex"}
    )
    restore_prompt: str = DEFAULT_PROMPT


def load(path: str | os.PathLike[str] | None = None) -> Config:
    """Read the config file; a missing file gives the defaults.

    Args:
        path: Config file; defaults to $TMUX2REX_CONFIG, then
            ~/.config/tmux2rex/config.toml.

    Returns:
        The settings.

    Raises:
        ValueError: If the file exists but is not valid.
    """
    p = Path(path or os.environ.get("TMUX2REX_CONFIG") or DEFAULT_PATH).expanduser()
    cfg = Config()
    if not p.is_file():
        return cfg
    try:
        data = tomllib.loads(p.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{p}: {e}") from e
    if "tail_lines" in data:
        if not isinstance(data["tail_lines"], int) or data["tail_lines"] < 0:
            raise ValueError(f"{p}: tail_lines must be a non-negative integer")
        cfg.tail_lines = data["tail_lines"]
    for home, cmd in (data.get("accounts") or {}).items():
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError(f"{p}: [accounts] {home!r} needs a command")
        cfg.accounts[str(Path(home).expanduser())] = cmd.strip()
    for agent, cmd in (data.get("scrollback") or {}).items():
        if agent not in ("claude", "codex") or not isinstance(cmd, str):
            raise ValueError(f"{p}: [scrollback] keys are claude and codex")
        cfg.scrollback[agent] = cmd.strip()
    if "restore_prompt" in data:
        text = data["restore_prompt"]
        if not isinstance(text, str) or CONTROL.search(text):
            raise ValueError(
                f"{p}: restore_prompt must be one line of text (\"\" for none)"
            )
        cfg.restore_prompt = text.strip()
    return cfg
