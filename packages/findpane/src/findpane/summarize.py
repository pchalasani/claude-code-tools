"""Writing a card's summary from a pane's tail with a model."""

from __future__ import annotations

from findpane.cards import Card
from findpane.config import Config, Host
from findpane.llm import chat

PROMPT = """Below is the end of a coding agent's terminal ({app}), in the folder
{cwd}, in a pane titled "{title}".

In at most three short lines, say which project this agent is working on, on
what task or problem, and where it stands. Name projects, files, features,
commands and issue or PR numbers when you see them. No preamble.

--- terminal ---
{tail}
"""


def messages(card: Card, tail: str) -> list[dict]:
    """The chat request that turns a tail into a card summary."""
    return [{"role": "user", "content": PROMPT.format(
        app=card.app, cwd=card.cwd or "?", title=card.title or "?", tail=tail)}]


def summarizer(cfg: Config):
    """A function that summarizes a tail with the host's model profile."""

    def summarize(host: Host, card: Card, tail: str) -> str:
        model = cfg.models[host.summarizer or ""]
        return chat(model, messages(card, tail), max_tokens=1500)

    return summarize
