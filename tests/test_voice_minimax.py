"""Tests for the voice plugin's MiniMax speech transport."""

import json
import runpy
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/voice/scripts/minimax_speech.py"


@pytest.mark.parametrize(
    ("region", "host"), [("global", "api.minimax.io"), ("cn", "api.minimaxi.com")]
)
def test_speech_request(monkeypatch, region, host):
    monkeypatch.setenv("MINIMAX_API_KEY", "test")
    monkeypatch.setenv("MINIMAX_REGION", region)
    wav = b"RIFF\x04\x00\x00\x00WAVE"
    response = BytesIO(
        json.dumps(
            {"base_resp": {"status_code": 0}, "data": {"audio": wav.hex()}}
        ).encode()
    )
    response.status = 200
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        conn.getresponse.return_value = response
        synthesize = runpy.run_path(str(SCRIPT))["synthesize"]
        assert synthesize('Say "hello"', "English_expressive_narrator") == wav
    connect.assert_called_once_with(host, timeout=90)
    method, path = conn.request.call_args.args
    assert (method, path) == ("POST", "/v1/t2a_v2")
    params = conn.request.call_args.kwargs
    assert params["headers"]["Authorization"] == "Bearer test"
    payload = json.loads(params["body"])
    assert payload["model"] == "speech-2.8-hd"
    assert payload["text"] == 'Say "hello"'
    assert payload["voice_setting"]["voice_id"] == "English_expressive_narrator"
    assert payload["audio_setting"]["format"] == "wav"
    conn.close.assert_called_once()


@pytest.mark.parametrize(
    "status,result",
    [
        (403, {}),
        (200, {"base_resp": {"status_code": 1004}}),
        (200, {"base_resp": {"status_code": 0}, "data": {"audio": "00"}}),
    ],
)
def test_speech_errors(monkeypatch, status, result):
    monkeypatch.setenv("MINIMAX_API_KEY", "test")
    response = BytesIO(json.dumps(result).encode())
    response.status = status
    with patch("http.client.HTTPSConnection") as connect:
        connect.return_value.getresponse.return_value = response
        synthesize = runpy.run_path(str(SCRIPT))["synthesize"]
        with pytest.raises(ValueError):
            synthesize("test", "")
