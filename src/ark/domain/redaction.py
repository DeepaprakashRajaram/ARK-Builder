"""Remove secrets from text before it is stored or shown (SEC-11, threat T11).

A pure policy: the store applies it to every text value it writes. It covers
every pattern `tools/secret_scan.py` blocks at commit time, and more. It errs
toward redacting: a false positive costs a few characters of a log line; a
miss leaks a credential.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import cast

_KEYS: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
    )),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")),
    ("openrouter-key", re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}")),
    ("openai-key", re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    ("google-key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("github-token", re.compile(
        r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    )),
    ("aws-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("pypi-token", re.compile(r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{16,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
]  # fmt: skip

# The value part only, so the reader still sees which setting was involved.
_BEARER = re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]{8,})")
# Base64 credentials nearly always contain a digit, '+', '/' or '='; prose words do not.
_BASIC = re.compile(r"(?i)(\bbasic\s+)((?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{12,}={0,2})")
# Token *counts* (input_tokens=120000) are usage data, not secrets.
_TOKEN_COUNT_KEY = re.compile(r"(?i)tokens(?:_|\b)")
_URL_PASSWORD = re.compile(r"([a-z][a-z0-9+.-]*://[^\s:/@]+:)([^\s@/]+)(@)", re.I)
_ASSIGNMENT = re.compile(
    r"(?i)(\b[a-z0-9_]*(?:api[_-]?key|secret|passw(?:or)?d|token|credential|private[_-]?key)"
    r"[a-z0-9_]*\b[\"']?\s*[:=]\s*[\"']?)([^\s\"'\\,;]{6,})"
)


def redact(text: str) -> str:
    """Return `text` with every recognised secret replaced by `[REDACTED:<kind>]`."""
    for kind, pattern in _KEYS:
        text = pattern.sub(f"[REDACTED:{kind}]", text)
    text = _BEARER.sub(r"\1[REDACTED:bearer]", text)
    text = _BASIC.sub(r"\1[REDACTED:basic-auth]", text)
    text = _URL_PASSWORD.sub(r"\1[REDACTED:password]\3", text)
    return _ASSIGNMENT.sub(_redact_value, text)


def redact_value(text: str) -> str:
    """Redact one stored text value, keeping JSON text valid JSON.

    Several event values are JSON documents held as strings (a brief, a
    design). Redacting their raw text can cut through an escape and leave
    JSON nobody can read back, so a value that parses as JSON is redacted
    string by string inside, and re-serialised only if something changed.
    """
    if text[:1] not in "{[":
        return redact(text)
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return redact(text)
    changed = False

    def walk(node: object) -> object:
        nonlocal changed
        if isinstance(node, str):
            clean = redact_value(node)
            changed = changed or clean != node
            return clean
        if isinstance(node, list):
            return [walk(v) for v in cast(list[object], node)]
        if isinstance(node, dict):
            out: dict[str, object] = {}
            for k, v in cast(dict[object, object], node).items():
                key = str(k)
                if isinstance(v, str) and _secret_setting(key, v):
                    changed = True
                    out[key] = "[REDACTED:value]"
                else:
                    out[key] = walk(v)
            return out
        return node

    cleaned = walk(parsed)
    result = json.dumps(cleaned, ensure_ascii=False) if changed else text
    # Belt and braces: never keep a secret just to keep the JSON valid.
    return result if not find_secrets(result) else redact(text)


_SECRET_KEY = re.compile(
    r"(?i)^[a-z0-9_]*(?:api[_-]?key|secret|passw(?:or)?d|token|credential|private[_-]?key)"
    r"[a-z0-9_]*$"
)


def _secret_setting(key: str, value: str) -> bool:
    """A JSON entry whose key names a secret, like `"password": "…"`."""
    clean = value.strip()
    if len(clean) < 6 or clean.startswith("[REDACTED:"):
        return False
    if clean.isdigit() and _TOKEN_COUNT_KEY.search(key):
        return False
    return _SECRET_KEY.fullmatch(key) is not None


def _redact_value(match: re.Match[str]) -> str:
    value = match.group(2)
    if value.startswith("[REDACTED:"):
        return match.group(0)
    if value.isdigit() and _TOKEN_COUNT_KEY.search(match.group(1)):
        return match.group(0)
    return match.group(1) + "[REDACTED:value]"


def stored_text_problems(value: object, path: str = "") -> list[str]:
    """Text in a submission that the store's redaction would change, as problems.

    ARK hashes what it asks the user to approve, then stores it with secrets
    redacted. If redaction changes approved text (`api_key=key`, a `secret = `
    line in an instruction), the stored copy no longer matches the hash, so
    the approval can never stand, and a worker would read `[REDACTED]`.
    Submissions are refused instead, so the model rephrases.
    """
    problems: list[str] = []
    if isinstance(value, str):
        encoded = json.dumps(value, ensure_ascii=False)
        if redact_value(value) != value or redact_value(encoded) != encoded:
            changed = redact(value)
            at = next(
                (i for i, (a, b) in enumerate(zip(value, changed, strict=False)) if a != b),
                min(len(value), len(changed)),
            )
            near = value[max(0, at - 40) : at].replace("\n", " ")
            problems.append(
                f"{path or 'the text'}: ARK's secret scan would hide part of this text (after "
                f"{near!r}). Rephrase it without a name=value for key, token, secret or "
                "password names, for example 'pass the key as the api_key argument'"
            )
    elif isinstance(value, Mapping):
        for key, item in cast("Mapping[object, object]", value).items():
            problems += stored_text_problems(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list | tuple):
        for n, item in enumerate(cast("Sequence[object]", value), start=1):
            problems += stored_text_problems(item, f"{path}[{n}]")
    return problems


def find_secrets(text: str) -> tuple[str, ...]:
    """Return sorted unique secret kinds detected in `text` (never returns secret values)."""
    found: set[str] = set()
    for kind, pattern in _KEYS:
        if pattern.search(text):
            found.add(kind)
    if _BEARER.search(text):
        found.add("bearer")
    if _BASIC.search(text):
        found.add("basic-auth")
    if _URL_PASSWORD.search(text):
        found.add("url-password")
    for match in _ASSIGNMENT.finditer(text):
        value = match.group(2)
        if value.startswith("[REDACTED:"):
            continue
        if value.isdigit() and _TOKEN_COUNT_KEY.search(match.group(1)):
            continue
        found.add("credential-assignment")
        break
    return tuple(sorted(found))
