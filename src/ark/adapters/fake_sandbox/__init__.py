"""In-memory fake sandbox adapter for contract testing (S1.3)."""

from .provider import FakeSandbox, FakeSandboxProvider

__all__ = ["FakeSandbox", "FakeSandboxProvider"]
