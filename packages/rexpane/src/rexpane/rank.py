"""Ranking cards against what the person wants to do.

Three rankers, all returning one score from 0 to 1 per card:

- ``words``: shared words, weighted by how rare they are among the cards. No
  model, instant, and a fair fallback.
- ``llm``: one chat call to an OpenAI-compatible model that scores every card.
- ``sysone``: a decision model (such as Jev) asked one yes/no question per
  card in one call, through the ``sysone`` client.
- ``gemini``: the same questions, asked of Google's Gemini Decision 1.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from rexpane.cards import Card
from rexpane.config import Config
from rexpane import decide as gemini
from rexpane.llm import chat

STOP = frozenset("""a an and are as at be but by for from had has have how i if in
into is it its me my no not of on or our so than that the their them then there these
they this to too up us was we were what when where which who why will with you your
again also just need needs want wants get got make about after before some can could
would should do does done""".split())


@dataclass
class Match:
    """A card and how well it fits the task."""

    card: Card
    score: float


@dataclass
class Result:
    """The best cards for a task, and whether the best one fits well."""

    matches: list[Match]
    confident: bool
    ranker: str


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if len(w) < 3 or w in STOP:
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


def words_scores(task: str, cards: list[Card]) -> list[float]:
    """Each card's share of the task's words, rare words counting more."""
    want = _words(task)
    have = [_words(c.text()) for c in cards]
    if not want or not cards:
        return [0.0] * len(cards)
    n = len(cards)

    def weight(w: str) -> float:
        df = sum(w in h for h in have)
        return math.log(1 + n / (df or 0.5))

    total = sum(weight(w) for w in want)
    return [round(sum(weight(w) for w in want if w in h) / total, 4) for h in have]


MODEL_CARD_CHARS = 300


def _listing(cards: list[Card], private: frozenset[str] = frozenset()) -> str:
    # Short cards keep one request for dozens of panes fast. A private host's
    # cards go without their screen text.
    return "\n\n".join(
        f"[{i}] {c.text(0 if c.host in private else MODEL_CARD_CHARS)}"
        for i, c in enumerate(cards, 1))


def llm_prompt(task: str, cards: list[Card],
               private: frozenset[str] = frozenset()) -> list[dict]:
    """The chat messages that ask a model to score every card."""
    system = (
        "You route a task to the coding-agent terminal pane best placed to do "
        "it: the pane already working on that project, topic or problem. For "
        "every pane, give the probability (0 to 1) that the task belongs "
        "there. Several panes can score high, or none. List only panes "
        "above 0.1. Answer with JSON only: "
        '{"scores": {"1": 0.0, "2": 0.0}}')
    user = f"Task: {task}\n\nPanes:\n\n{_listing(cards, private)}"
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def parse_scores(text: str, n: int) -> list[float]:
    """Scores for ``n`` cards from a model's reply; missing ones are 0.

    Raises:
        ValueError: If the reply holds no ``{"scores": ...}`` object.
    """
    for m in reversed(list(re.finditer(r"\{[^{}]*\{[^{}]*\}[^{}]*\}", text))):
        try:
            scores = json.loads(m.group(0)).get("scores")
        except json.JSONDecodeError:
            continue
        if isinstance(scores, dict):
            out, usable = [0.0] * n, 0
            for key, value in scores.items():
                # Accept "3" and also "[3]" or "pane 3".
                num = re.fullmatch(r"\D*(\d+)\D*", str(key))
                v = _score(value)
                if num and 1 <= int(num.group(1)) <= n and v is not None:
                    out[int(num.group(1)) - 1] = v
                    usable += 1
            if scores and not usable:
                raise ValueError(f"no usable scores in: {text[:200]!r}")
            return out
    raise ValueError(f"no scores in the model's reply: {text[:200]!r}")


def sysone_questions(task: str, cards: list[Card],
                     private: frozenset[str] = frozenset()) -> tuple[str, dict]:
    """The state and one yes/no question per card, for a decision model."""
    state = f"Task: {task}\n\nPanes:\n\n{_listing(cards, private)}"
    qs = {f"p{i}": {"type": "noul", "instructions":
                    f"Is pane [{i}] the right place to do this task: is it "
                    "already working on that project, topic or problem?"}
          for i in range(1, len(cards) + 1)}
    return state, qs


def sysone_scores(reply: dict, n: int) -> list[float]:
    """Scores for ``n`` cards from a decision model's answers.

    Raises:
        ValueError: If the reply holds no answers at all.
    """
    answers = reply.get("answers") if isinstance(reply, dict) else None
    if isinstance(reply, dict) and reply.get("error"):
        raise ValueError(f"decision model failed: {str(reply['error'])[:200]}")
    out, usable = [], 0
    for i in range(1, n + 1):
        got = (answers or {}).get(f"p{i}") if isinstance(answers, dict) else None
        if isinstance(got, dict) and got.get("error"):
            raise ValueError(f"decision model failed on pane {i}: {got['error']}")
        v = _score(got.get("noul") if isinstance(got, dict) else None)
        usable += v is not None
        out.append(v or 0.0)
    if not usable:
        raise ValueError(f"no answers from the decision model: {str(reply)[:200]}")
    return out


def _score(value: object) -> float | None:
    """A score from 0 to 1, or None when ``value`` isn't a finite number."""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return min(1.0, max(0.0, v)) if math.isfinite(v) else None


def scores_for(cfg: Config, task: str, cards: list[Card]) -> list[float]:
    """Every card's score with the configured ranker."""
    kind = cfg.ranker.kind
    private = frozenset(h.name for h in cfg.hosts if h.private)
    if kind == "llm":
        model = cfg.models[cfg.ranker.model or ""]
        return parse_scores(chat(model, llm_prompt(task, cards, private),
                                 max_tokens=3000),
                            len(cards))
    if kind == "sysone":
        try:
            from sysone import decide
        except ImportError as e:
            raise RuntimeError("the sysone ranker needs the sysone package "
                               "installed next to rexpane") from e
        state, qs = sysone_questions(task, cards, private)
        return sysone_scores(decide(state, qs, backend=cfg.ranker.backend),
                             len(cards))
    if kind == "gemini":
        state, qs = sysone_questions(task, cards, private)
        key = gemini.api_key(cfg.ranker.api_key_env, cfg.ranker.env_file)
        return sysone_scores(gemini.decide(state, qs, key), len(cards))
    return words_scores(task, cards)


def rank(cfg: Config, task: str, cards: list[Card]) -> Result:
    """The ``cfg.top`` best cards for ``task``, best first."""
    if not cards:
        return Result(matches=[], confident=False, ranker=cfg.ranker.kind)
    scores = scores_for(cfg, task, cards)
    order = sorted(range(len(cards)), key=lambda i: -scores[i])[: cfg.top]
    matches = [Match(cards[i], scores[i]) for i in order if scores[i] > 0]
    confident = bool(matches) and matches[0].score >= cfg.min_score
    return Result(matches=matches, confident=confident, ranker=cfg.ranker.kind)
