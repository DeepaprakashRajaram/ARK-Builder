"""Accounts and invitations, kept in memory."""

from __future__ import annotations

BLOCKED_DOMAINS: frozenset[str] = frozenset({"example.com", "mailinator.com"})


class InvalidEmail(ValueError):
    """The address is not acceptable."""


def validate_email(email: str, _blocked: frozenset[str] = BLOCKED_DOMAINS) -> str:
    """Strip, lower-case and check an address; return it normalised."""
    normalised = email.strip().lower()
    if normalised.count("@") != 1:
        raise InvalidEmail(normalised)
    local, domain = normalised.split("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise InvalidEmail(normalised)
    if domain in _blocked:
        raise InvalidEmail(normalised)
    return normalised


class Registry:
    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.invites: set[str] = set()

    def register_user(self, email: str, name: str) -> str:
        email = validate_email(email)
        if email in self.users:
            raise ValueError(f"already registered: {email}")
        self.users[email] = name
        return email

    def update_email(self, old: str, new: str) -> str:
        old = old.strip().lower()
        if old not in self.users:
            raise KeyError(old)
        new = validate_email(new)
        if new in self.users and new != old:
            raise ValueError(f"already registered: {new}")
        self.users[new] = self.users.pop(old)
        return new

    def invite_user(self, email: str) -> str:
        email = validate_email(email)
        self.invites.add(email)
        return email
