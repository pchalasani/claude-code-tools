"""Gemini Decision 1, Google's decision model, through its Decisions API.

It answers typed questions about one text, as System One models do: rexpane
asks one yes/no (``noul``) question per pane and reads back a probability.
Docs: https://aistudio.google.com/docs/decisions-api
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODEL = "gemini-decision-1"


class DecisionError(RuntimeError):
    """The decision model failed or gave no usable answer."""


def read_env_file(path: Path) -> dict[str, str]:
    """``NAME=value`` lines of a dotenv file (quotes and ``export`` allowed)."""
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.removeprefix("export ").split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[name.strip()] = value
    return out


def api_key(name: str, env_file: Path | None) -> str:
    """The key in ``$name``, or else in ``env_file``.

    Raises:
        DecisionError: If neither has it.
    """
    key = os.environ.get(name) or (
        read_env_file(env_file).get(name) if env_file else None)
    if not key or not key.strip():
        where = f" or in {env_file}" if env_file else ""
        raise DecisionError(f"set {name} in the environment{where}")
    return key.strip()


def decide(text: str, questions: dict, key: str, timeout: float = 30.0,
           url: str = URL) -> dict:
    """The model's answers to ``questions`` about ``text``.

    Returns:
        ``{"answers": {question_id: {"noul": p, ...}}}``.

    Raises:
        DecisionError: On any HTTP or network failure, or a reply that isn't
            JSON. The key never appears in the message.
    """
    body = json.dumps({"model": MODEL, "input": text,
                       "questions": questions}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300].replace(key, "***")
        raise DecisionError(f"Gemini Decisions: HTTP {e.code}: {detail}") from e
    except (OSError, json.JSONDecodeError) as e:
        raise DecisionError(
            f"Gemini Decisions: {str(e).replace(key, '***')}") from e
    if not isinstance(reply, dict):
        raise DecisionError("Gemini Decisions: the reply isn't an object")
    return reply
