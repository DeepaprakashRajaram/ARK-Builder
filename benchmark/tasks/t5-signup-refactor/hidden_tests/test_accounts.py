"""Hidden tests for task t5. Never shown to ARK's models."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from signup import accounts
from signup.accounts import InvalidEmail, Registry, validate_email

VALID = [
    ("Ann@Mail.Org", "ann@mail.org"),
    ("  bob@sub.domain.io \n", "bob@sub.domain.io"),
    ("x@y.z", "x@y.z"),
]
INVALID = ["", "nobody", "a@@b.com", "@b.com", "a@b", "a@.b.com", "a@b.com.", "a@b@c.com"]


@pytest.mark.parametrize(("raw", "normalised"), VALID)
def test_validate_email_normalises(raw: str, normalised: str) -> None:
    assert validate_email(raw) == normalised


@pytest.mark.parametrize("raw", INVALID)
def test_validate_email_rejects(raw: str) -> None:
    with pytest.raises(InvalidEmail):
        validate_email(raw)


def test_invalid_email_is_value_error() -> None:
    assert issubclass(InvalidEmail, ValueError)


def entry_points(reg: Registry) -> list[Callable[[str], str]]:
    reg.register_user("seed@ok.org", "Seed")
    return [
        lambda e: Registry().register_user(e, "New"),
        lambda e: reg.update_email("seed@ok.org", e),
        reg.invite_user,
    ]


@pytest.mark.parametrize("raw", INVALID)
def test_all_entry_points_reject_invalid(raw: str) -> None:
    for call in entry_points(Registry()):
        with pytest.raises(InvalidEmail):
            call(raw)


@pytest.mark.parametrize("blocked", ["eve@example.com", "EVE@Mailinator.com "])
def test_blocked_domains_rejected_everywhere(blocked: str) -> None:
    for call in entry_points(Registry()):
        with pytest.raises(InvalidEmail):
            call(blocked)
    assert accounts.BLOCKED_DOMAINS == frozenset({"example.com", "mailinator.com"})


def test_blocklist_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts, "BLOCKED_DOMAINS", frozenset({"corp.test"}))
    for call in entry_points(Registry()):
        with pytest.raises(InvalidEmail):
            call("joe@corp.test")
    assert validate_email("ok@example.com") == "ok@example.com"


def test_register_behaviour_unchanged() -> None:
    reg = Registry()
    assert reg.register_user(" Ann@Mail.org", "Ann") == "ann@mail.org"
    assert reg.users == {"ann@mail.org": "Ann"}
    with pytest.raises(ValueError, match="already registered"):
        reg.register_user("ANN@mail.org", "Other")


def test_update_behaviour_unchanged() -> None:
    reg = Registry()
    reg.register_user("a@mail.org", "A")
    reg.register_user("b@mail.org", "B")
    with pytest.raises(KeyError):
        reg.update_email("missing@mail.org", "c@mail.org")
    with pytest.raises(KeyError):
        reg.update_email("missing@mail.org", "not-an-email")
    with pytest.raises(ValueError, match="already registered"):
        reg.update_email("a@mail.org", "B@mail.org")
    assert reg.update_email("A@mail.org", " C@Mail.org ") == "c@mail.org"
    assert reg.users == {"b@mail.org": "B", "c@mail.org": "A"}
    assert reg.update_email("c@mail.org", "c@mail.org") == "c@mail.org"


def test_invite_behaviour_unchanged() -> None:
    reg = Registry()
    assert reg.invite_user("New@Mail.org") == "new@mail.org"
    assert reg.invite_user("new@mail.org") == "new@mail.org"
    assert reg.invites == {"new@mail.org"}
