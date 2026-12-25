"""Tests for S3.1 Python stack pack and stdlib AST public-signature extractor."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ark.verify import (
    PackError,
    extract_module_signatures,
    extract_tree_signatures,
    fetch_wheelhouse,
    load_pack,
    materialize_template,
    sha256_file,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"
TASKS_ROOT = REPO / "benchmark" / "tasks"


def test_python_pack_manifest_is_valid_and_data_only() -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.id == "python"
    assert pack.schema_version == 1
    assert "@sha256:" in pack.image_digest
    assert set(pack.commands) == {"install", "build", "lint", "type_check", "test"}
    assert pack.ledger_extractor == "python_ast"
    assert pack.guidance_path.is_file()
    assert pack.tools_requirements_path is not None and pack.tools_requirements_path.is_file()
    assert pack.tools_guest_dir.startswith("/") and not pack.tools_guest_dir.startswith(
        "/workspace"
    )
    assert pack.tools_guest_requirements.startswith(
        "/"
    ) and not pack.tools_guest_requirements.startswith("/workspace")
    # Packs must never contain Python files (enforced by ARCHITECTURE §3 & check_imports.py).
    assert list((REPO / "packs").rglob("*.py")) == []


def test_load_pack_rejects_tools_inside_workspace_or_escaping(tmp_path: Path) -> None:
    pack_dir = tmp_path / "badtools"
    (pack_dir / "template").mkdir(parents=True)
    (pack_dir / "guidance.md").write_text("hi\n", encoding="utf-8")
    (pack_dir / "tools-requirements.txt").write_text("", encoding="utf-8")
    digest = "docker.io/sbx/shell@sha256:" + "b" * 64
    for tools_block, match in (
        (
            'requirements = "../../evil.txt"\nguest_dir = "/tmp/t"\n'
            'guest_requirements = "/tmp/t.txt"\nguest_wheels_dir = "/tmp/w"',
            "escapes",
        ),
        (
            'requirements = "tools-requirements.txt"\nguest_dir = "/workspace/.ark-tools"\n'
            'guest_requirements = "/tmp/t.txt"\nguest_wheels_dir = "/tmp/w"',
            "outside /workspace",
        ),
        (
            'requirements = "tools-requirements.txt"\nguest_dir = "/tmp/t"\n'
            'guest_requirements = "/workspace/tools.txt"\nguest_wheels_dir = "/tmp/w"',
            "outside /workspace",
        ),
        (
            'requirements = "tools-requirements.txt"\nguest_dir = "/tmp/t"\n'
            'guest_requirements = "/tmp/t.txt"\nguest_wheels_dir = "/workspace/.ark-wheels"',
            "outside /workspace",
        ),
    ):
        (pack_dir / "pack.toml").write_text(
            f"""
schema_version = 1
id = "bad"
name = "Bad"
image_digest = "{digest}"

[tools]
{tools_block}

[commands]
install = ["true"]
build = ["true"]
lint = ["true"]
type_check = ["true"]
test = ["true"]

[formats]
test_result = "t"
lint_result = "l"
type_check_result = "c"

[network]
registry_domains = []

[boundaries]
check = "none"
source_roots = ["src"]

[template]
dir = "template"

[ledger]
extractor = "python_ast"
extensions = [".py"]

[guidance]
file = "guidance.md"
""",
            encoding="utf-8",
        )
        with pytest.raises(PackError, match=match):
            load_pack(pack_dir)


def test_load_pack_rejects_unpinned_image_digest(tmp_path: Path) -> None:
    pack_dir = tmp_path / "badpack"
    (pack_dir / "template").mkdir(parents=True)
    (pack_dir / "guidance.md").write_text("hi\n", encoding="utf-8")
    (pack_dir / "pack.toml").write_text(
        """
schema_version = 1
id = "bad"
name = "Bad"
image_digest = "python:3.13"

[commands]
install = ["true"]
build = ["true"]
lint = ["true"]
type_check = ["true"]
test = ["true"]

[formats]
test_result = "t"
lint_result = "l"
type_check_result = "c"

[network]
registry_domains = []

[boundaries]
check = "none"
source_roots = ["src"]

[template]
dir = "template"

[ledger]
extractor = "python_ast"
extensions = [".py"]

[guidance]
file = "guidance.md"
""",
        encoding="utf-8",
    )
    with pytest.raises(PackError, match="@sha256"):
        load_pack(pack_dir)


def test_load_pack_rejects_path_traversal(tmp_path: Path) -> None:
    pack_dir = tmp_path / "escape"
    (pack_dir / "template").mkdir(parents=True)
    (pack_dir / "guidance.md").write_text("hi\n", encoding="utf-8")
    digest = "docker.io/sbx/shell@sha256:" + "a" * 64
    for bad_section in (
        '[template]\ndir = "../../outside"',
        '[guidance]\nfile = "../../outside.md"',
    ):
        tmpl = bad_section if "[template]" in bad_section else '[template]\ndir = "template"'
        guid = bad_section if "[guidance]" in bad_section else '[guidance]\nfile = "guidance.md"'
        (pack_dir / "pack.toml").write_text(
            f"""
schema_version = 1
id = "esc"
name = "Esc"
image_digest = "{digest}"

[commands]
install = ["true"]
build = ["true"]
lint = ["true"]
type_check = ["true"]
test = ["true"]

[formats]
test_result = "t"
lint_result = "l"
type_check_result = "c"

[network]
registry_domains = []

[boundaries]
check = "none"
source_roots = ["src"]

{tmpl}

[ledger]
extractor = "python_ast"
extensions = [".py"]

{guid}
""",
            encoding="utf-8",
        )
        with pytest.raises(PackError, match="escapes"):
            load_pack(pack_dir)


def test_empty_template_valid_with_host_tools(
    tmp_path: Path,
) -> None:
    pack = load_pack(PYTHON_PACK_DIR)
    files = materialize_template(pack)
    assert set(files) == {"pyproject.toml", "src/app/__init__.py", "tests/test_smoke.py"}

    for rel, data in files.items():
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    # Verify build, lint, type-check, and test offline using this host's hash-locked tools.
    checks = [
        [sys.executable, "-m", "compileall", "-q", "src"],
        [sys.executable, "-m", "ruff", "check", "src", "tests"],
        [sys.executable, "-m", "pyright"],
        [sys.executable, "-m", "pytest", "-q"],
    ]
    import os

    full_env = {**os.environ, "PYTHONPATH": str(tmp_path / "src")}
    for cmd in checks:
        res = subprocess.run(
            cmd, cwd=tmp_path, env=full_env, capture_output=True, text=True, check=False
        )
        assert res.returncode == 0, f"{cmd} failed:\n{res.stdout}\n{res.stderr}"


def test_extractor_matches_handwritten_benchmark_task_references() -> None:
    expected: dict[str, tuple[str, ...]] = {
        "t1-slugify": (
            "textkit.strings.normalize_space(text: str) -> str",
            "textkit.strings.truncate(text: str, width: int, suffix: str = '...') -> str",
            "textkit.strings.slugify(title: str, max_len: int = 50) -> str",
        ),
        "t2-parse-duration": (
            "timekit.durations.UNITS: tuple[tuple[str, int], ...]",
            "timekit.durations.format_duration(seconds: int) -> str",
            "timekit.durations.parse_duration(text: str) -> int",
        ),
        "t3-order-report": (
            "shop.report.Summary(order_count: int, paid_cents: int, refunded_cents: int, "
            "pending_count: int, top_customer: str | None)",
            "shop.report.summarize(orders: Iterable[Order]) -> Summary",
            "shop.report.render(summary: Summary) -> str",
        ),
        "t4-inventory-items": (
            "inventory.cli.main(argv: Sequence[str] | None = None) -> int",
            "inventory.models.Item(sku: str, name: str, qty: int, price_cents: int)",
            "inventory.models.Item.value_cents -> int (property)",
            "inventory.reports.low_stock(items: Iterable[Item], threshold: int = 5) -> list[str]",
            "inventory.reports.stock_value_cents(items: Iterable[Item]) -> int",
            "inventory.storage.FIELDS",
            "inventory.storage.load(path: str) -> list[Item]",
            "inventory.storage.save(path: str, items: Sequence[Item]) -> None",
        ),
        "t5-signup-refactor": (
            "signup.accounts.BLOCKED_DOMAINS: frozenset[str]",
            "signup.accounts.InvalidEmail(ValueError)",
            "signup.accounts.validate_email(email: str) -> str",
            "signup.accounts.Registry",
            "signup.accounts.Registry.register_user(email: str, name: str) -> str",
            "signup.accounts.Registry.update_email(old: str, new: str) -> str",
            "signup.accounts.Registry.invite_user(email: str) -> str",
        ),
        "t6-month-range-bug": (
            "calendarkit.ranges.days_in_month(year: int, month: int) -> int",
            "calendarkit.ranges.month_range(start: dt.date, end: dt.date) -> list[tuple[int, int]]",
        ),
    }

    for task_id, want in expected.items():
        ref_src = TASKS_ROOT / task_id / "reference" / "src"
        got = tuple(s.signature for s in extract_tree_signatures(ref_src))
        assert got == want, f"mismatch for {task_id}: {got!r} != {want!r}"


def test_wheelhouse_reuses_cache_retries_and_deletes_wrong_hash(tmp_path: Path) -> None:
    import hashlib
    import io
    import json
    import urllib.error
    import urllib.request

    data = b"fake-wheel-bytes"
    digest = hashlib.sha256(data).hexdigest()
    lockfile = tmp_path / "tools-requirements.txt"
    lockfile.write_text(f"demo==1.0.0 \\\n    --hash=sha256:{digest}\n", encoding="utf-8")
    wheelhouse = tmp_path / "wheelhouse"

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    calls = {"api": 0, "whl": 0}

    def flaky_opener(req: urllib.request.Request, timeout_s: float) -> _FakeResp:
        del timeout_s
        if req.full_url.endswith("/json"):
            calls["api"] += 1
            body = json.dumps(
                {
                    "urls": [
                        {
                            "packagetype": "bdist_wheel",
                            "filename": "demo-1.0.0-py3-none-any.whl",
                            "url": "https://files.pythonhosted.org/demo.whl",
                            "digests": {"sha256": digest},
                        }
                    ]
                }
            ).encode()
            return _FakeResp(body)
        calls["whl"] += 1
        if calls["whl"] == 1:
            raise urllib.error.URLError("transient drop")
        return _FakeResp(data)

    # First call retries once and downloads cleanly.
    got = fetch_wheelhouse(lockfile, wheelhouse, url_opener=flaky_opener, retries=2)
    assert len(got) == 1
    assert got[0].name == "demo-1.0.0-py3-none-any.whl"
    assert sha256_file(got[0]) == digest
    assert calls["whl"] == 2

    # Second call reuses the cached file with zero network calls.
    calls_before = dict(calls)
    reused = fetch_wheelhouse(lockfile, wheelhouse, url_opener=flaky_opener, retries=1)
    assert reused == got
    assert calls == calls_before

    # Wrong hash deletes the file and fails loudly.
    bad_wh = tmp_path / "bad-wheelhouse"
    bad_lock = tmp_path / "bad-lock.txt"
    bad_lock.write_text(f"demo==1.0.0 --hash=sha256:{'0' * 64}\n", encoding="utf-8")

    def bad_opener(req: urllib.request.Request, timeout_s: float) -> _FakeResp:
        del timeout_s
        if req.full_url.endswith("/json"):
            body = json.dumps(
                {
                    "urls": [
                        {
                            "packagetype": "bdist_wheel",
                            "filename": "demo-1.0.0-py3-none-any.whl",
                            "url": "https://files.pythonhosted.org/demo.whl",
                            "digests": {"sha256": "0" * 64},
                        }
                    ]
                }
            ).encode()
            return _FakeResp(body)
        return _FakeResp(b"corrupted-bytes")

    with pytest.raises(PackError, match="sha256 mismatch"):
        fetch_wheelhouse(bad_lock, bad_wh, url_opener=bad_opener, retries=2)
    assert list(bad_wh.glob("*")) == []


@pytest.mark.parametrize(
    "bad_name",
    ["../evil.whl", "sub/evil.whl", "sub\\evil.whl", "evil.tar.gz", ""],
)
def test_wheelhouse_rejects_unsafe_pypi_filename(tmp_path: Path, bad_name: str) -> None:
    import io
    import json
    import urllib.request

    digest = "a" * 64
    lockfile = tmp_path / "lock.txt"
    lockfile.write_text(f"demo==1.0.0 --hash=sha256:{digest}\n", encoding="utf-8")

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def opener(req: urllib.request.Request, timeout_s: float) -> _FakeResp:
        del req, timeout_s
        body = json.dumps(
            {
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": bad_name,
                        "url": "https://files.pythonhosted.org/demo.whl",
                        "digests": {"sha256": digest},
                    }
                ]
            }
        ).encode()
        return _FakeResp(body)

    with pytest.raises(PackError, match="unsafe wheel filename"):
        fetch_wheelhouse(lockfile, tmp_path / "wh", url_opener=opener, retries=1)


def test_extractor_respects_dunder_all_async_and_private_names() -> None:
    source = """
_HIDDEN = 1
def _helper() -> None: ...
def ignored() -> int: return 0
async def fetch(url: str, *, timeout: int = 5) -> bytes: ...
__all__ = ["fetch"]
"""
    got = extract_module_signatures("net.client", source)
    assert [s.signature for s in got] == [
        "async net.client.fetch(url: str, *, timeout: int = 5) -> bytes"
    ]


def test_a_quoted_forward_reference_gives_the_same_signature_as_the_plain_annotation() -> None:
    from ark.verify.ledger import extract_module_signatures

    stub = (
        "from typing import Literal\n"
        "def f(t: 'RateTable', k: Literal['a', 'b']) -> 'list[int]': ..."
    )
    code = (
        "from typing import Literal\nfrom r import RateTable\n"
        "def f(t: RateTable, k: Literal['a', 'b']) -> list[int]:\n    return []\n"
    )
    planned = extract_module_signatures("m", stub)[0].signature
    built = extract_module_signatures("m", code)[0].signature
    assert planned == built == "m.f(t: RateTable, k: Literal['a', 'b']) -> list[int]"


def test_a_reexported_class_counts_as_provided_by_the_package() -> None:
    from ark.verify.integrity import DeclaredSymbol, check_ledger

    files = {
        "src/kvstore/__init__.py": b'"""kvstore."""\nfrom kvstore.store import Store\n',
        "src/kvstore/store.py": (
            b"class Store:\n    def get(self, key: str) -> str:\n        return key\n"
        ),
        "src/kvstore/cli.py": b"from .store import Store as S\n",
    }
    declared = [
        DeclaredSymbol("kvstore.Store", "kvstore.Store"),
        DeclaredSymbol("kvstore.Store.get", "kvstore.Store.get(key: str) -> str"),
        DeclaredSymbol("kvstore.cli.S.get", "kvstore.cli.S.get(key: str) -> str"),
    ]
    assert check_ledger(files, declared) == ()
    missing = check_ledger(files, [DeclaredSymbol("kvstore.Nope", "kvstore.Nope")])
    assert [f.code for f in missing] == ["ledger_missing"]
