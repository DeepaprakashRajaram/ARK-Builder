"""A local helper model for small text-only jobs (B8): Ollama on this machine."""

from .ollama import OllamaHelper, helper_from_env

__all__ = ["OllamaHelper", "helper_from_env"]
