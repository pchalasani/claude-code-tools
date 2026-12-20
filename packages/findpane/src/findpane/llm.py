"""A minimal client for OpenAI-compatible chat endpoints (standard library only)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from findpane.config import Model


class LLMError(RuntimeError):
    """The model endpoint failed or answered with nothing usable."""


def _request(model: Model, path: str, body: dict | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if model.api_key_env:
        key = os.environ.get(model.api_key_env)
        if not key:
            raise LLMError(f"{model.name}: ${model.api_key_env} is not set")
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{model.base_url}{path}", data=data,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=model.timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise LLMError(f"{model.name}: HTTP {e.code}: {detail}") from e
    except (OSError, json.JSONDecodeError) as e:
        raise LLMError(f"{model.name}: {e}") from e


def model_id(model: Model) -> str:
    """The model's id, or the first one its server lists when none is set."""
    if model.model:
        return model.model
    listed = _request(model, "/models").get("data") or []
    if not listed:
        raise LLMError(f"{model.name}: the server lists no models")
    return listed[0]["id"]


def chat(model: Model, messages: list[dict], max_tokens: int = 400) -> str:
    """The model's reply to ``messages``."""
    body = {"model": model_id(model), "messages": messages,
            "max_tokens": max_tokens, "temperature": 0, **model.extra_body}
    reply = _request(model, "/chat/completions", body)
    try:
        text = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError(f"{model.name}: unexpected reply {str(reply)[:200]}") from e
    if reply["choices"][0].get("finish_reason") == "length":
        raise LLMError(f"{model.name}: the reply was cut off (out of tokens; a "
                       "reasoning model may need extra_body)")
    # Some servers leave a reasoning model's thinking in the reply.
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
    if not text:
        why = reply["choices"][0].get("finish_reason")
        hint = " (out of tokens; a reasoning model may need extra_body)" if (
            why == "length") else ""
        raise LLMError(f"{model.name}: empty reply{hint}")
    return text
