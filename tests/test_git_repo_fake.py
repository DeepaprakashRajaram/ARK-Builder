"""Contract tests for `FakeProjectRepo` (S1.5)."""

from __future__ import annotations

import pytest
from tests.git_repo_contract import ProjectRepoContract

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.domain.ids import CommitId


class _FakeHarness:
    def __init__(self) -> None:
        self.repo = FakeProjectRepo({"init.txt": b"init"})

    def read_disk(self, rel: str) -> bytes | None:
        return self.repo.read_disk_file(rel)

    def write_disk(self, rel: str, data: bytes | None) -> None:
        self.repo.simulate_disk_edit(rel, data)

    def add_ignored(self, rel: str, data: bytes) -> None:
        self.repo.simulate_ignored_file(rel, data)

    def add_unsaveable(self, rel: str) -> None:
        self.repo.simulate_unsaveable(rel)

    def ref_tip(self, ref_name: str) -> CommitId | None:
        return self.repo.ref(ref_name)

    def external_commit(self, files: dict[str, bytes]) -> CommitId:
        return self.repo.simulate_external_commit(files)


class TestFakeProjectRepo(ProjectRepoContract):
    """Run `ProjectRepoContract` against `FakeProjectRepo`."""

    @pytest.fixture
    def harness(self) -> _FakeHarness:
        return _FakeHarness()
