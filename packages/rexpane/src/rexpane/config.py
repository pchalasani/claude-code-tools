"""The rexpane config file (TOML), with defaults for every setting.

Without a file, rexpane watches the local Rex server and ranks panes by the
words they share with the task, so it works with no model at all.
"""

from __future__ import annotations

import math
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_APPS = ["claude-code", "codex", "pi"]
RANKERS = ("words", "llm", "sysone", "gemini")


class ConfigError(ValueError):
    """The config file can't be used; the message says why."""


@dataclass
class Model:
    """An OpenAI-compatible chat endpoint.

    Attributes:
        name: The profile's name in the config file.
        base_url: Address up to and including ``/v1``.
        model: Model id; empty means the first one the server lists.
        api_key_env: Environment variable holding the API key, if any.
        timeout: Seconds to wait for an answer.
        extra_body: More fields for every request, such as
            ``{"reasoning_effort": "low"}`` to keep a reasoning model quick.
    """

    name: str
    base_url: str
    model: str = ""
    api_key_env: str | None = None
    timeout: float = 60.0
    extra_body: dict = field(default_factory=dict)


@dataclass
class Host:
    """A Rex server to watch.

    Attributes:
        name: Short name shown next to its panes.
        ssh: SSH destination to run ``rex`` on; None for this machine.
        rex: The rex executable on that machine.
        summarizer: Model profile that writes this host's cards, or None to
            keep the trimmed tail as the card (``summarizer = false`` in the
            file).
        private: Keep this host's screens away from every model: no summary,
            and model rankers see only the pane's name, session and folder.
    """

    name: str
    ssh: str | None = None
    rex: str = "rex"
    summarizer: str | None = None
    private: bool = False


@dataclass
class Ranker:
    """How panes are ranked against a task.

    Attributes:
        kind: ``words`` (shared words, no model), ``llm`` (a model profile),
            ``sysone`` (a decision model through the sysone package) or
            ``gemini`` (Google's Gemini Decision 1).
        model: Model profile, for ``llm``.
        backend: sysone backend name or URL, for ``sysone``.
        api_key_env: Environment variable holding the key, for ``gemini``.
        env_file: A dotenv file to read that variable from when it isn't
            set, for ``gemini`` (the Rex action runs without your shell's
            environment).
    """

    kind: str = "words"
    model: str | None = None
    backend: str = "jev"
    api_key_env: str = "GEMINI_API_KEY"
    env_file: Path | None = None


@dataclass
class Config:
    """Everything rexpane reads from its config file."""

    hosts: list[Host]
    models: dict[str, Model] = field(default_factory=dict)
    ranker: Ranker = field(default_factory=Ranker)
    summarizer: str | None = None
    apps: list[str] = field(default_factory=lambda: list(DEFAULT_APPS))
    tail_lines: int = 100
    top: int = 3
    min_score: float = 0.5
    state_dir: Path = field(
        default_factory=lambda: Path("~/.local/state/rexpane").expanduser())


def default_path() -> Path:
    """The config file rexpane reads: ``$REXPANE_CONFIG`` or the XDG path."""
    if env := os.environ.get("REXPANE_CONFIG"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "rexpane" / "config.toml"


def _take(table: dict, allowed: set[str], where: str) -> dict:
    extra = sorted(set(table) - allowed)
    if extra:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(extra)}")
    return table


def _number(table: dict, key: str, default: float, kind: type, least: float,
            where: str = "", most: float = 10_000) -> Any:
    """``table[key]`` as a number of ``kind``, from ``least`` to ``most``.

    Raises:
        ConfigError: If it isn't such a number.
    """
    value = table.get(key, default)
    name = f"{where}.{key}" if where else key
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))):
        raise ConfigError(f"{name}: must be a number, not {value!r}")
    if kind is int and value != int(value):
        raise ConfigError(f"{name}: must be a whole number")
    if not least <= value <= most:
        raise ConfigError(f"{name}: must be from {least} to {most}")
    try:
        return kind(value)
    except OverflowError as e:
        raise ConfigError(f"{name}: {e}") from e


def load(path: Path | None = None) -> Config:
    """Read the config file, or the defaults when it doesn't exist.

    Args:
        path: The file; ``default_path()`` when None.

    Raises:
        ConfigError: If the file is invalid or refers to an unknown model.
    """
    path = path or default_path()
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return Config(hosts=[Host(name="local")])
    except (ValueError, OSError) as e:  # TOMLDecodeError is a ValueError
        raise ConfigError(f"{path}: {e}") from e
    top_keys = {"hosts", "models", "ranker", "summarizer", "apps", "tail_lines",
                "top", "min_score", "state_dir"}
    _take(raw, top_keys, str(path))

    models = {}
    for name, m in (raw.get("models") or {}).items():
        _take(m, {"base_url", "model", "api_key_env", "timeout", "extra_body"},
              f"models.{name}")
        if "base_url" not in m:
            raise ConfigError(f"models.{name}: base_url is required")
        models[name] = Model(name=name, base_url=m["base_url"].rstrip("/"),
                             model=m.get("model", ""),
                             api_key_env=m.get("api_key_env"),
                             timeout=_number(m, "timeout", 60.0, float, 0.1,
                                             f"models.{name}"),
                             extra_body=dict(m.get("extra_body") or {}))

    def model_ref(name: str | None, where: str) -> str | None:
        if name is not None and name not in models:
            raise ConfigError(f"{where}: no model profile named {name!r}")
        return name

    top_summarizer = raw.get("summarizer")
    summarizer = model_ref(None if top_summarizer is False else top_summarizer,
                           "summarizer")
    hosts, seen = [], set()
    for h in raw.get("hosts") or [{"name": "local"}]:
        _take(h, {"name", "ssh", "rex", "summarizer", "private"}, "hosts")
        name = h.get("name")
        if not name:
            raise ConfigError("hosts: every host needs a name")
        if name in seen:
            raise ConfigError(f"hosts: {name!r} is listed twice")
        seen.add(name)
        private = bool(h.get("private", False))
        own = h.get("summarizer", summarizer)
        if private or own is False:
            own = None
        hosts.append(Host(name=name, ssh=h.get("ssh"), rex=h.get("rex", "rex"),
                          summarizer=model_ref(own, f"hosts.{name}"),
                          private=private))

    r = _take(raw.get("ranker") or {},
              {"kind", "model", "backend", "api_key_env", "env_file"}, "ranker")
    for k in ("api_key_env", "env_file"):
        if k in r and not (isinstance(r[k], str) and r[k].strip()):
            raise ConfigError(f"ranker: {k} must be a non-empty string")
    ranker = Ranker(kind=r.get("kind", "words"), model=r.get("model"),
                    backend=r.get("backend", "jev"),
                    api_key_env=r.get("api_key_env", "GEMINI_API_KEY"),
                    env_file=(Path(r["env_file"]).expanduser()
                              if "env_file" in r else None))
    if ranker.kind not in RANKERS:
        raise ConfigError(f"ranker: kind must be one of {', '.join(RANKERS)}")
    if ranker.kind == "llm" and not ranker.model:
        raise ConfigError("ranker: kind 'llm' needs model = a model profile")
    model_ref(ranker.model, "ranker")

    cfg = Config(hosts=hosts, models=models, ranker=ranker, summarizer=summarizer)
    if "apps" in raw:
        apps = raw["apps"]
        if not (isinstance(apps, list) and apps
                and all(isinstance(a, str) for a in apps)):
            raise ConfigError('apps: a list of agent names, e.g. ["codex"]')
        cfg.apps = apps
    cfg.tail_lines = _number(raw, "tail_lines", cfg.tail_lines, int, 1)
    cfg.top = _number(raw, "top", cfg.top, int, 1)
    cfg.min_score = _number(raw, "min_score", cfg.min_score, float, 0, most=1)
    if "state_dir" in raw:
        cfg.state_dir = Path(raw["state_dir"]).expanduser()
    return cfg
