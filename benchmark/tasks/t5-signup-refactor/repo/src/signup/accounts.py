"""Accounts and invitations, kept in memory."""

from __future__ import annotations


class InvalidEmail(ValueError):
    """The address is not acceptable."""


class Registry:
    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.invites: set[str] = set()

    def register_user(self, email: str, name: str) -> str:
        email = email.strip().lower()
        if email.count("@") != 1:
            raise InvalidEmail(email)
        local, domain = email.split("@")
        if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise InvalidEmail(email)
        if email in self.users:
            raise ValueError(f"already registered: {email}")
        self.users[email] = name
        return email

    def update_email(self, old: str, new: str) -> str:
        old = old.strip().lower()
        if old not in self.users:
            raise KeyError(old)
        new = new.strip().lower()
        if new.count("@") != 1:
            raise InvalidEmail(new)
        local, domain = new.split("@")
        if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise InvalidEmail(new)
        if new in self.users and new != old:
            raise ValueError(f"already registered: {new}")
        self.users[new] = self.users.pop(old)
        return new

    def invite_user(self, email: str) -> str:
        email = email.strip().lower()
        if email.count("@") != 1:
            raise InvalidEmail(email)
        local, domain = email.split("@")
        if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise InvalidEmail(email)
        self.invites.add(email)
        return email
