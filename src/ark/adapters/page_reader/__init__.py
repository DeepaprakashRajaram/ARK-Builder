"""Public web page reader for the research session (S4.2, ADR-023)."""

from .reader import USER_AGENT, HttpPageReader, Resolver, system_resolver

__all__ = ["USER_AGENT", "HttpPageReader", "Resolver", "system_resolver"]
