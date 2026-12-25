"""A local model through Ollama's HTTP API on loopback (implements `TextHelper`, B8).

Opt-in: ARK uses it only when `ARK_LOCAL_MODEL` names a model the user pulled
(`ollama pull <model>`). It answers small text-only jobs, such as intake's
scope check, that would otherwise take a Claude session. It talks to
`127.0.0.1` only, never raises, and returns `Unavailable` on any failure, so
ARK falls back to Claude. Its reply is untrusted text like any model's: the
caller parses it strictly.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from urllib.parse import urlparse

from ark.domain.intake import as_object
from ark.domain.values import TextJob, Unavailable

DEFAULT_URL = "http://127.0.0.1:11434"
MAX_BYTES = 1024 * 1024
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})

#: (url, JSON body) -> (HTTP status, body). Raises OSError on failure.
Post = Callable[[str, bytes, float], tuple[int, bytes]]


def _post(url: str, body: bytes, timeout_s: float) -> tuple[int, bytes]:
    req = urllib.request.Request(  # noqa: S310 - loopback http, checked by the caller
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise OSError("reply too large")
            return int(getattr(resp, "status", 200)), data
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class OllamaHelper:
    def __init__(
        self, model: str, url: str = DEFAULT_URL, *, post: Post = _post, timeout_s: float = 60.0
    ) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "http" or parsed.hostname not in LOOPBACK:
            raise ValueError(f"the local model must be on this machine (http://127.0.0.1): {url}")
        self._model = model
        self._url = url.rstrip("/") + "/api/generate"
        self._post = post
        self._timeout_s = timeout_s

    def complete(self, job: TextJob) -> str | Unavailable:
        body = json.dumps(
            {
                "model": self._model,
                "prompt": job.text,
                "stream": False,
                "options": {"temperature": 0},
            }
        ).encode("utf-8")
        try:
            status, data = self._post(self._url, body, self._timeout_s)
        except (OSError, ValueError) as exc:
            return Unavailable(f"the local model is unreachable: {exc}")
        if status != 200:
            return Unavailable(f"the local model returned HTTP {status}")
        try:
            reply = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return Unavailable(f"the local model sent unreadable JSON: {exc}")
        text = (as_object(reply) or {}).get("response")
        return text if isinstance(text, str) and text.strip() else Unavailable("an empty reply")


def helper_from_env(env: Mapping[str, str] | None = None) -> OllamaHelper | None:
    """`ARK_LOCAL_MODEL` (and optionally `ARK_LOCAL_MODEL_URL`), or None when not set."""
    values = os.environ if env is None else env
    model = values.get("ARK_LOCAL_MODEL", "").strip()
    if not model:
        return None
    return OllamaHelper(
        model, values.get("ARK_LOCAL_MODEL_URL", DEFAULT_URL).strip() or DEFAULT_URL
    )


__all__ = ["DEFAULT_URL", "OllamaHelper", "helper_from_env"]
