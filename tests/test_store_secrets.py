"""S1.2 exit criterion: planted secrets never reach the file (SEC-11).

Fake secrets are assembled at runtime so this file itself does not trip the
repository's commit-time secret scanner.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tools.secret_scan import scan_bytes

from ark.adapters.store import SqliteStore, StoreError
from ark.domain.ids import ProjectId, RunId
from ark.domain.redaction import redact
from ark.domain.run import new_run
from ark.domain.values import Event, StateChange


def _fake(*parts: str) -> str:
    return "".join(parts)


BODY = "Q7r9T2x8K4m1Z6p3W5n0Y8b2"
SECRETS = {
    "anthropic-key": _fake("sk-", "ant-", "api03-", BODY),
    "openrouter-key": _fake("sk-", "or-v1-", BODY),
    "openai-key": _fake("sk-", "proj-", BODY, BODY),
    "google-key": _fake("AI", "za", BODY),
    "github-token": _fake("gh", "p_", BODY),
    "github-pat": _fake("github", "_pat_", BODY),
    "aws-key": _fake("AK", "IA", "Q7R9T2X8K4M1Z6P3"),
    "slack-token": _fake("xo", "xb-", "1234567890-", BODY),
    "huggingface-token": _fake("h", "f_", BODY),
    "pypi-token": _fake("py", "pi-", "AgEIcHlwaS5vcmc", BODY),
    "jwt": _fake("ey", "J", BODY, ".", "ey", "J", BODY, ".", BODY),
    "private-key": _fake(
        "-----BEGIN ", "RSA PRIVATE KEY-----\n", BODY, "\n-----END ", "RSA PRIVATE KEY-----"
    ),
}
# Secrets recognised by their context rather than their shape.
CONTEXT = {
    "bearer": (_fake("Authorization: Bearer ", BODY), BODY),
    "url-password": (_fake("https://deploy:", BODY, "@example.org/repo"), BODY),
    "assignment": (_fake("ANTHROPIC_API_KEY=", BODY), BODY),
    "quoted-assignment": (_fake('{"password": "', BODY, '"}'), BODY),
    "token-colon": (_fake("token: ", BODY), BODY),
    "basic-auth": (
        _fake("Authorization: Basic ", "dXNlcjpw", "YXNzd29yZA=="),
        "dXNlcjpwYXNzd29yZA==",
    ),
    "numeric-password": (_fake("password=", "12345678"), "12345678"),
}


@pytest.mark.parametrize("kind", sorted(SECRETS))
def test_each_secret_shape_is_redacted(kind: str) -> None:
    secret = SECRETS[kind]
    out = redact(f"before {secret} after")
    assert secret not in out
    assert BODY not in out
    assert out.startswith("before ") and out.endswith(" after")


@pytest.mark.parametrize("kind", sorted(CONTEXT))
def test_secrets_in_context_are_redacted(kind: str) -> None:
    text, secret = CONTEXT[kind]
    out = redact(text)
    assert secret not in out
    assert "[REDACTED:" in out


@pytest.mark.parametrize(
    "text",
    [
        "input_tokens=120000",
        "max_tokens=100000",
        "tokens_used=987654",
        "cached_tokens: 4096",
        "a basic configuration file",
        "Basic Authentication is weak",
    ],
)
def test_usage_counts_and_prose_survive(text: str) -> None:
    """Token counts are usage data (ADR-011), not secrets (S1.2 review, finding 1)."""
    assert redact(text) == text


@pytest.mark.parametrize("kind", sorted(SECRETS))
def test_commit_scanner_blocks_every_key_shape_the_store_redacts(kind: str) -> None:
    """The two lists must not drift apart: what the store scrubs, Git must refuse."""
    assert scan_bytes("planted.txt", SECRETS[kind].encode()), kind


def test_ordinary_text_is_left_alone() -> None:
    text = "ran pytest: 12 passed in 0.4s; see tests/test_tokenizer.py; version=1.2.3"
    assert redact(text) == text


def _read_everything(tmp_path: Path) -> bytes:
    # The lock file holds one zero byte and is OS-locked while open, so it is skipped.
    files = [p for p in sorted(tmp_path.iterdir()) if p.is_file() and p.suffix != ".lock"]
    return b"".join(p.read_bytes() for p in files)


def test_planted_secrets_never_reach_any_file(tmp_path: Path) -> None:
    every = list(SECRETS.values()) + [t for t, _ in CONTEXT.values()]
    db = tmp_path / "ark.db"
    with SqliteStore.open(db) as s:
        s.add_project(ProjectId("p1"), f"demo {every[0]}", f"E:/x/{SECRETS['github-token']}")
        s.add_run(RunId("r1"), ProjectId("p1"), new_run(), {}, [Event("run.created", {})])
        for i, text in enumerate(every):
            s.append([Event("tool.output", {"text": text, "n": i})], StateChange(RunId("r1")))
        # Read while open too: the write-ahead log holds recent pages.
        assert (tmp_path / "ark.db-wal").exists()
        during = _read_everything(tmp_path)
        events = s.events(RunId("r1"))
    after = _read_everything(tmp_path)
    for blob in (during, after):
        assert BODY.encode() not in blob
        for secret in SECRETS.values():
            assert secret.encode() not in blob
    assert all("[REDACTED:" in str(e.payload.get("text")) for e in events[1:])


def test_error_messages_do_not_echo_payload_text(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(ProjectId("p1"), "demo", "x")
        with pytest.raises(ValueError) as bad_kind:
            s.append([Event(f"bad {SECRETS['aws-key']}", {})], StateChange(RunId("r1")))
        with pytest.raises(StoreError) as unknown:
            s.append([Event("ok", {"text": SECRETS["aws-key"]})], StateChange(RunId("nope")))
    for error in (bad_kind.value, unknown.value):
        assert SECRETS["aws-key"] not in str(error)


def test_a_json_value_stays_valid_json_after_redaction(tmp_path: Path) -> None:
    """A trial brief quoting `api_key=os.environ.get("…")` was stored as broken JSON."""
    import json

    from ark.domain.redaction import redact_value

    brief = json.dumps(
        {
            "text": 'client = Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))',
            "note": "token=abcdef1234567890",
            "password": "abcdef1234567890",
        }
    )
    clean = redact_value(brief)
    parsed = json.loads(clean)  # still JSON
    assert parsed["note"] == "token=[REDACTED:value]"
    assert parsed["password"] == "[REDACTED:value]"  # noqa: S105  # the key names a secret
    assert "ANTHROPIC_API_KEY" in parsed["text"]
    assert redact_value('{"a": "nothing secret"}') == '{"a": "nothing secret"}'  # unchanged
    assert redact_value("password=hunter22") == "password=[REDACTED:value]"


def test_stored_text_problems_find_text_the_store_would_change() -> None:
    from ark.domain.redaction import stored_text_problems

    submission = {
        "tasks": [
            {
                "id": "T1",
                "instructions": "client.messages.create(model=model, max_tokens=MAX_TOKENS)",
            },
            {"id": "T2", "instructions": "Read the key from the environment and pass it on."},
        ],
        "notes": "secret = getpass('Secret: ')",
    }
    problems = stored_text_problems(submission)
    assert len(problems) == 2
    assert problems[0].startswith("tasks[1].instructions: ARK's secret scan would hide")
    assert "(after 'messages.create(model=model, max_tokens='" in problems[0]
    assert problems[1].startswith("notes:")
    assert stored_text_problems({"text": "Use 1024 tokens at most; ask for the passphrase."}) == []
