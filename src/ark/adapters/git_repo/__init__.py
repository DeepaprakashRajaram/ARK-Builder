"""Host Git `ProjectRepo` adapter (S1.5, SEC-08)."""

from .repo import GitProjectRepo, init_git_repo

__all__ = ["GitProjectRepo", "init_git_repo"]
