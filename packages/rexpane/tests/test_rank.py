"""Ranking cards against a task."""

import json
import os
import urllib.request

import pytest

from rexpane.cards import Card
from rexpane.config import Config, Host, Model, Ranker
from rexpane.rank import (
    llm_prompt,
    parse_scores,
    rank,
    sysone_questions,
    sysone_scores,
    words_scores,
)


def card(i: int, title: str, summary: str, host: str = "moby") -> Card:
    return Card(id=f"{host}/block:{i}", host=host, session_id="session:1",
                session="work", window_id="window:1", block_id=f"block:{i}",
                label="shell", title=title, cwd=f"/Users/me/Git/{title}",
                app="claude-code", state="idle", status_at="t", summary=summary)


CARDS = [
    card(1, "langroid", "Released langroid 0.70.8 and merged the lockfile PR."),
    card(2, "keepup", "Fixing the keepup feed scraper for Hacker News stories."),
    card(3, "rex-tools", "Built rexsnap to restore agents after a Rex restart."),
]


def test_words_prefers_shared_rare_words() -> None:
    s = words_scores("the hacker news scraper is broken again", CARDS)
    assert max(range(3), key=lambda i: s[i]) == 1
    assert all(0.0 <= v <= 1.0 for v in s)


def test_words_scores_zero_when_nothing_matches() -> None:
    assert words_scores("order a pizza", CARDS) == [0.0, 0.0, 0.0]


def test_rank_returns_the_top_cards_and_says_if_it_is_sure() -> None:
    cfg = Config(hosts=[Host("moby")], top=2, min_score=0.3)
    res = rank(cfg, "restore my agents after a Rex restart", CARDS)
    assert res.matches[0].card.id == "moby/block:3" and len(res.matches) <= 2
    assert res.confident
    res = rank(cfg, "order a pizza", CARDS)
    assert not res.confident


def test_rank_with_no_cards() -> None:
    res = rank(Config(hosts=[Host("moby")]), "anything", [])
    assert res.matches == [] and not res.confident


def test_llm_prompt_numbers_every_card() -> None:
    msgs = llm_prompt("fix the scraper", CARDS)
    body = msgs[-1]["content"]
    assert "fix the scraper" in body
    assert "[1]" in body and "[3]" in body and "keepup" in body


def test_parse_scores_reads_json_even_inside_prose() -> None:
    text = 'Sure!\n```json\n{"scores": {"1": 0.1, "2": 0.9, "3": "0.2"}}\n```'
    assert parse_scores(text, 3) == [0.1, 0.9, 0.2]


def test_parse_scores_fills_gaps_and_clamps() -> None:
    assert parse_scores('{"scores": {"2": 7}}', 3) == [0.0, 1.0, 0.0]


def test_parse_scores_refuses_text_without_scores() -> None:
    with pytest.raises(ValueError):
        parse_scores("I don't know", 3)


def test_sysone_questions_ask_about_each_pane() -> None:
    state, qs = sysone_questions("fix the scraper", CARDS)
    assert "fix the scraper" in state and "[2]" in state
    assert list(qs) == ["p1", "p2", "p3"]
    assert qs["p2"]["type"] == "noul"
    assert "[2]" in qs["p2"]["instructions"]


def test_sysone_scores_reads_the_answers() -> None:
    answers = {"answers": {"p1": {"noul": 0.2}, "p2": {"noul": 0.95}}}
    assert sysone_scores(answers, 3) == [0.2, 0.95, 0.0]


def fractal_model() -> Model | None:
    url = os.environ.get("REXPANE_TEST_LLM", "http://fractal:8080/v1")
    try:
        with urllib.request.urlopen(f"{url}/models", timeout=3) as r:
            json.load(r)
    except OSError:
        return None
    return Model(name="test", base_url=url, timeout=120,
                 extra_body={"reasoning_effort": "low"})


@pytest.mark.skipif(fractal_model() is None, reason="no local model answering")
def test_llm_ranker_against_a_real_model() -> None:
    m = fractal_model()
    cfg = Config(hosts=[Host("moby")], models={"test": m},
                 ranker=Ranker(kind="llm", model="test"), top=1)
    res = rank(cfg, "the Hacker News scraper broke again", CARDS)
    assert res.matches[0].card.id == "moby/block:2"


def test_model_cards_are_cut_short() -> None:
    long = card(9, "big", "x" * 5000)
    assert len(llm_prompt("t", [long])[-1]["content"]) < 1000


def test_panes_that_score_nothing_are_left_out() -> None:
    res = rank(Config(hosts=[Host("moby")]), "order a pizza", CARDS)
    assert res.matches == [] and not res.confident


def test_private_hosts_send_no_screen_text_to_models() -> None:
    secret = card(5, "payroll", "Salary table for Q3", host="work")
    body = llm_prompt("t", [secret, CARDS[0]], frozenset({"work"}))[-1]["content"]
    assert "payroll" in body and "Salary" not in body
    assert "lockfile" in body
    state, _ = sysone_questions("t", [secret], frozenset({"work"}))
    assert "Salary" not in state


def test_sysone_reply_without_answers_is_an_error() -> None:
    with pytest.raises(ValueError):
        sysone_scores({"error": "backend down"}, 3)


def test_sysone_answers_must_hold_finite_numbers() -> None:
    with pytest.raises(ValueError):
        sysone_scores({"answers": {"p1": {"error": "timeout"}}}, 2)
    assert sysone_scores({"answers": {"p1": {"noul": "1e999"},
                                      "p2": {"noul": 0.4}}}, 2) == [0.0, 0.4]
    assert parse_scores('{"scores": {"1": "nan", "2": 0.3}}', 2) == [0.0, 0.3]


def test_unusable_or_failed_scores_are_errors() -> None:
    with pytest.raises(ValueError):
        parse_scores('{"scores": {"1": "N/A"}}', 1)
    assert parse_scores('{"scores": {}}', 2) == [0.0, 0.0]
    with pytest.raises(ValueError):
        sysone_scores({"answers": {"p1": {"noul": 0.0},
                                   "p2": {"error": "timeout"}}}, 2)


def test_scores_keyed_like_the_listing_are_read() -> None:
    assert parse_scores('{"scores": {"[2]": 0.9}}', 2) == [0.0, 0.9]
    with pytest.raises(ValueError):
        parse_scores('{"scores": {"7": 0.9}}', 2)


def test_a_top_level_decision_error_is_an_error() -> None:
    with pytest.raises(ValueError):
        sysone_scores({"error": "timeout", "answers": {"p1": {"noul": 0.7}}}, 2)


def test_a_stalled_ranker_gives_way_to_words_at_the_deadline(monkeypatch):
    import socket
    import time

    from rexpane.cli import rank_cards

    # A model endpoint that accepts the request and never answers.
    for v in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(v, "127.0.0.1")  # reach it directly
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    url = f"http://127.0.0.1:{srv.getsockname()[1]}/v1"
    m = Model(name="test", base_url=url, timeout=120, api_key_env="")
    cfg = Config(hosts=[Host("moby")], models={"test": m},
                 ranker=Ranker(kind="llm", model="test"), top=1)
    t0 = time.monotonic()
    res, why = rank_cards(cfg, "the hacker news scraper", CARDS, deadline=0.5)
    assert time.monotonic() - t0 < 5
    assert res.ranker == "words" and res.matches
    assert "took over 0.5s" in why
    assert cfg.ranker.kind == "llm"  # the config itself is left alone
    srv.close()
