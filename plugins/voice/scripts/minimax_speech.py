"""Generate WAV audio using the MiniMax synchronous speech API."""

import json
import os
import sys
from http.client import HTTPException, HTTPSConnection


def synthesize(text: str, voice: str) -> bytes:
    key = os.environ.get("MINIMAX_API_KEY")
    if not key:
        raise ValueError("MINIMAX_API_KEY is required")
    hosts = {"global": "api.minimax.io", "cn": "api.minimaxi.com"}
    region = os.environ.get("MINIMAX_REGION", "global")
    if region not in hosts:
        raise ValueError("MINIMAX_REGION must be global or cn")
    payload = {
        "model": "speech-2.8-hd",
        "text": text,
        "stream": False,
        "output_format": "hex",
        "voice_setting": {"voice_id": voice or "English_expressive_narrator"},
        "audio_setting": {"format": "wav", "sample_rate": 24000, "channel": 1},
    }
    conn = HTTPSConnection(hosts[region], timeout=90)
    try:
        conn.request(
            "POST",
            "/v1/t2a_v2",
            body=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"MiniMax speech returned HTTP {response.status}")
        result = json.load(response)
    finally:
        conn.close()
    if result["base_resp"]["status_code"] != 0:
        raise ValueError(f"MiniMax speech error {result['base_resp']['status_code']}")
    audio = bytes.fromhex(result["data"]["audio"])
    if not audio.startswith(b"RIFF") or audio[8:12] != b"WAVE":
        raise ValueError("MiniMax speech returned invalid WAV data")
    return audio


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(synthesize(sys.stdin.read(), sys.argv[1]))
    except (ValueError, TypeError, KeyError, HTTPException, OSError) as exc:
        sys.exit(f"Error generating MiniMax speech: {exc}")
