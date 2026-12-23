"""The gemini ranker: Gemini Decision 1 through Google's Decisions API."""

import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from rexpane.cards import Card
from rexpane.config import Config, ConfigError, Host, Ranker, load
from rexpane.decide import DecisionError, api_key, decide
from rexpane.rank import rank


def card(i: int, title: str, summary: str) -> Card:
    return Card(id=f"moby/block:{i}", host="moby", session_id="session:1",
                session="work", window_id="window:1", block_id=f"block:{i}",
                label="shell", title=title, cwd=f"/Users/me/Git/{title}",
                app="claude-code", state="idle", status_at="t", summary=summary)


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p


def test_the_config_takes_a_gemini_ranker(tmp_path: Path) -> None:
    cfg = load(_write(tmp_path, '[ranker]\nkind = "gemini"\n'
                      'env_file = "~/keys.env"\n'))
    assert cfg.ranker.kind == "gemini"
    assert cfg.ranker.api_key_env == "GEMINI_API_KEY"
    assert cfg.ranker.env_file == Path("~/keys.env").expanduser()
    with pytest.raises(ConfigError, match="env_file"):
        load(_write(tmp_path, '[ranker]\nkind = "gemini"\nenv_file = 3\n'))


def test_the_key_comes_from_the_environment_or_the_env_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REXPANE_TEST_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text('# keys\nexport REXPANE_TEST_KEY="from-file"\n')
    assert api_key("REXPANE_TEST_KEY", env) == "from-file"
    for line in ('REXPANE_TEST_KEY="from-file" # work',
                 "REXPANE_TEST_KEY=from-file # work",
                 "REXPANE_TEST_KEY='from-file'"):
        env.write_text(line + "\n")
        assert api_key("REXPANE_TEST_KEY", env) == "from-file", line
    monkeypatch.setenv("REXPANE_TEST_KEY", "from-env")
    assert api_key("REXPANE_TEST_KEY", env) == "from-env"
    monkeypatch.setenv("REXPANE_TEST_KEY", "abc\ndef")
    with pytest.raises(DecisionError, match="control") as e:
        api_key("REXPANE_TEST_KEY", env)
    assert "abc" not in str(e.value)
    monkeypatch.delenv("REXPANE_TEST_KEY")
    env.write_text("REXPANE_TEST_KEY= # paste the key here\n")
    with pytest.raises(DecisionError, match="REXPANE_TEST_KEY"):
        api_key("REXPANE_TEST_KEY", env)
    with pytest.raises(DecisionError, match="REXPANE_TEST_KEY"):
        api_key("REXPANE_TEST_KEY", tmp_path / "missing.env")


class _Refuse(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # the name http.server calls
        # Unread bytes at close would reset the connection.
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(403)
        self.end_headers()
        # Echo the key back, as some error pages do.
        pad = "x" * 290  # the key straddles where the message is cut
        self.wfile.write(f"{pad}{self.headers['x-goog-api-key']}".encode())

    def log_message(self, *args: object) -> None:
        pass


def test_an_http_error_never_shows_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for v in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(v, "127.0.0.1")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Refuse)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/decisions"
    with pytest.raises(DecisionError) as e:
        decide("text", {"p1": {"type": "noul", "instructions": "?"}},
               "secret-key-123", url=url)
    srv.shutdown()
    assert "HTTP 403" in str(e.value) and "secret-key" not in str(e.value)


CARDS = [
    card(1, "proposal-a", "Writing the budget justification for the IARPA "
         "proposal: labor rates, travel and equipment costs."),
    card(2, "proposal-b", "Drafting the technical white paper for the IARPA "
         "proposal: approach, innovation and prior work."),
    card(3, "proposal-c", "Formatting the IARPA proposal cover page and "
         "checking the page limits."),
]


@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"),
                    reason="needs GEMINI_API_KEY")
def test_gemini_tells_look_alike_sessions_apart() -> None:
    cfg = Config(hosts=[Host("moby")], ranker=Ranker(kind="gemini"), top=3)
    res = rank(cfg, "fix the travel costs in the budget", CARDS)
    assert res.ranker == "gemini"
    assert res.matches[0].card.title == "proposal-a", json.dumps(
        [(m.card.title, m.score) for m in res.matches])


class _Echo(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # the name http.server calls
        # Unread bytes at close would reset the connection.
        self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers["x-goog-api-key"]
        body = {"answers": {"p1": {"error": f"Invalid key {key}"}}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args: object) -> None:
        pass


def test_a_reply_never_carries_the_key_on(monkeypatch: pytest.MonkeyPatch) -> None:
    for v in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(v, "127.0.0.1")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1beta/decisions"
    reply = decide("text", {"p1": {"type": "noul", "instructions": "?"}},
                   "secret-key-123", url=url)
    srv.shutdown()
    assert "secret-key" not in json.dumps(reply)


def test_a_key_with_a_delete_character_is_refused(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REXPANE_TEST_KEY", "abc\x7fdef")
    with pytest.raises(DecisionError, match="control"):
        api_key("REXPANE_TEST_KEY", None)
