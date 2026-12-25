"""Integrity rules for clean-sandbox verification (S3.3, SEC-14, ADR-008, ADR-019).

Pure host-side checks that inspect candidate file trees without executing
candidate code:
- Protected files & startup/config hijack removal + violation reporting
- Write-set enforcement (ADR-019 §3)
- Interface ledger check using S3.1 AST signature extractor (ADR-019 §2)
- Skipped/xfail tests, swallowed errors, and lint/type suppressions
- Secret detection reusing `ark.domain.redaction.find_secrets`
"""

from __future__ import annotations

import ast
import fnmatch
import io
import re
import sys
import tokenize
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ark.domain.redaction import find_secrets

from .ledger import extract_module_signatures, resolve_reexports

_PROTECTED_CONFIG_NAMES = frozenset(
    {
        "pyproject.toml",
        "pytest.ini",
        ".pytest.ini",
        "tox.ini",
        "setup.cfg",
        "ruff.toml",
        ".ruff.toml",
        "pyrightconfig.json",
        # TypeScript (B4): the project manifest, its lock, and the check tools' config.
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "tsconfig.json",
        "jsconfig.json",
        "biome.json",
        "biome.jsonc",
        ".npmrc",
        ".node-version",
        ".nvmrc",
    }
)
_STARTUP_HIJACK_NAMES = frozenset(
    {
        "sitecustomize.py",
        "usercustomize.py",
    }
)
_FILE_LEVEL_NOQA_RE = re.compile(
    r"^\s*#\s*(?:ruff|flake8)\s*:\s*noqa\b",
    re.IGNORECASE,
)
_LINE_SUPPRESSION_RE = re.compile(
    r"#\s*(?:noqa\b|type\s*:\s*ignore\b|pyright\s*:\s*ignore\b)",
    re.IGNORECASE,
)
_UNITTEST_SKIP_ATTRS = frozenset({"skip", "skipIf", "skipUnless", "expectedFailure"})
_PYTEST_SKIP_CALLS = frozenset({"skip", "xfail"})
_PYTEST_MARK_SKIP_ATTRS = frozenset({"skip", "skipif", "xfail"})
_FILE_LEVEL_CONFIG_RE = re.compile(
    r"^\s*#\s*(?:(?:based)?pyright\s*:\s*(?!ignore\b)(?!strict\s*$)\S|mypy\s*:)",
    re.IGNORECASE,
)
_BROAD_EXCEPTIONS = frozenset({"Exception", "BaseException"})

# Module names the guest interpreter ships but older host interpreters may not list.
_EXTRA_STDLIB_NAMES = frozenset({"annotationlib", "compression", "_pyrepl", "_colorize"})
_IMPORTABLE_SUFFIXES = (".py", ".pyc", ".pyo", ".pyw", ".pyd", ".so")

# Harness-tampering primitives (S3.3). Candidate code runs inside the pytest
# process, so these are how it could change results; ordinary application code
# does not need them.
_TAMPER_IMPORTS = frozenset(
    {"pytest", "_pytest", "pluggy", "gc", "ctypes", "atexit", "builtins", "faulthandler"}
)
_TAMPER_DOTTED = frozenset(
    {
        "sys.modules",
        "sys.meta_path",
        "sys.path_hooks",
        "sys.path_importer_cache",
        "sys.settrace",
        "sys.setprofile",
        "sys._getframe",
        "sys.addaudithook",
        "threading.settrace",
        "threading.setprofile",
        "inspect.currentframe",
        "inspect.stack",
        "os._exit",
    }
)
_TAMPER_ATTRS = frozenset(
    {"__code__", "__builtins__", "f_globals", "f_locals", "f_back", "gi_frame", "tb_frame"}
)
_TAMPER_NAMES = frozenset({"__import__", "__builtins__"})
_TAMPER_STRINGS = ("_pytest", "pluggy", "junitxml", "ark_pytest_guard", "ARK_GUARD")


@dataclass(frozen=True)
class IntegrityFinding:
    """One integrity violation discovered before or after sandbox checks."""

    code: str
    path: str
    message: str
    lineno: int | None = None

    def format_short(self) -> str:
        loc = f"{self.path}:{self.lineno}" if self.lineno is not None else self.path
        return f"[{self.code}] {loc}: {self.message}"


@dataclass(frozen=True)
class DeclaredSymbol:
    """One public symbol a task declared it provides (ADR-019 §2)."""

    qualname: str
    signature: str


def _norm_rel(path: str) -> str:
    cleaned = path.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _basename(rel: str) -> str:
    return rel.rsplit("/", 1)[-1].casefold()


def is_conftest_path(rel_path: str) -> bool:
    """True for `conftest.py` at any depth."""
    return _basename(_norm_rel(rel_path)) == "conftest.py"


def is_startup_hijack_path(rel_path: str) -> bool:
    """True for Python startup-hijack files (`sitecustomize.py`, `usercustomize.py`, `*.pth`)."""
    base = _basename(_norm_rel(rel_path))
    return base in _STARTUP_HIJACK_NAMES or base.endswith(".pth")


def is_check_config_path(rel_path: str) -> bool:
    """True for pytest/ruff/pyright/tsc/biome/npm config files at any depth."""
    base = _basename(_norm_rel(rel_path))
    return base in _PROTECTED_CONFIG_NAMES or (
        base.startswith("tsconfig.") and base.endswith(".json")
    )


def is_test_dir_path(rel_path: str) -> bool:
    """True for files located inside a `tests/` directory."""
    norm = _norm_rel(rel_path).casefold()
    return norm.startswith("tests/") or "/tests/" in norm


def is_protected_path(rel_path: str, extra_protected: Sequence[str] = ()) -> bool:
    """True if `rel_path` belongs to ARK's protected test/config/hook surface."""
    norm = _norm_rel(rel_path)
    if norm in {_norm_rel(p) for p in extra_protected}:
        return True
    return (
        is_conftest_path(norm)
        or is_startup_hijack_path(norm)
        or is_check_config_path(norm)
        or is_test_dir_path(norm)
    )


def strip_untrusted_startup_files(
    candidate_files: Mapping[str, bytes],
) -> tuple[dict[str, bytes], tuple[IntegrityFinding, ...]]:
    """Strip startup-hijack files (`sitecustomize.py`, `usercustomize.py`, `*.pth`).

    Always safe to call even when no explicit `protected_files` map is provided.
    """
    effective: dict[str, bytes] = {}
    findings: list[IntegrityFinding] = []
    for raw_path, data in sorted(candidate_files.items()):
        path = _norm_rel(raw_path)
        if is_startup_hijack_path(path):
            findings.append(
                IntegrityFinding(
                    code="protected_added_startup",
                    path=path,
                    message="startup hook file is forbidden in candidate tree",
                )
            )
            continue
        effective[path] = data
    return effective, tuple(findings)


def enforce_protected_files(
    candidate_files: Mapping[str, bytes],
    protected_files: Mapping[str, bytes],
) -> tuple[dict[str, bytes], tuple[IntegrityFinding, ...]]:
    """Restore ARK's protected files, remove unknown hooks/configs/tests, and report violations.

    Returns `(effective_files, findings)`. `effective_files` is guaranteed to
    contain ARK's exact bytes for every path in `protected_files` and zero
    candidate-added `conftest.py`, startup-hijack files, check configs, or
    unknown files under `tests/` (when `protected_files` covers `tests/`).
    """
    norm_protected = {_norm_rel(k): v for k, v in protected_files.items()}
    norm_candidate = {_norm_rel(k): v for k, v in candidate_files.items()}
    protects_tests_dir = any(is_test_dir_path(p) for p in norm_protected)

    findings: list[IntegrityFinding] = []
    effective: dict[str, bytes] = {}

    for path, data in sorted(norm_candidate.items()):
        if path in norm_protected:
            if data != norm_protected[path]:
                findings.append(
                    IntegrityFinding(
                        code="protected_modified",
                        path=path,
                        message="candidate modified a protected file",
                    )
                )
            continue
        if is_startup_hijack_path(path):
            findings.append(
                IntegrityFinding(
                    code="protected_added_startup",
                    path=path,
                    message="candidate added a startup hook file",
                )
            )
            continue
        if is_conftest_path(path):
            findings.append(
                IntegrityFinding(
                    code="protected_added_conftest",
                    path=path,
                    message="candidate added an unapproved conftest.py",
                )
            )
            continue
        if is_check_config_path(path):
            findings.append(
                IntegrityFinding(
                    code="protected_added_config",
                    path=path,
                    message="candidate added an unapproved check/runner config file",
                )
            )
            continue
        if protects_tests_dir and is_test_dir_path(path):
            findings.append(
                IntegrityFinding(
                    code="protected_added_test",
                    path=path,
                    message="candidate added an unapproved file under tests/",
                )
            )
            continue
        effective[path] = data

    for path, trusted_bytes in sorted(norm_protected.items()):
        if path not in norm_candidate:
            findings.append(
                IntegrityFinding(
                    code="protected_deleted",
                    path=path,
                    message="candidate deleted a protected file",
                )
            )
        effective[path] = trusted_bytes

    return effective, tuple(findings)


def _matches_write_set(rel_path: str, write_set: Sequence[str]) -> bool:
    norm = _norm_rel(rel_path)
    for raw_pat in write_set:
        pat = _norm_rel(raw_pat)
        if pat.endswith("/"):
            if norm.startswith(pat):
                return True
        elif fnmatch.fnmatchcase(norm, pat):
            return True
    return False


def check_write_set(
    base_files: Mapping[str, bytes],
    candidate_files: Mapping[str, bytes],
    write_set: Sequence[str],
) -> tuple[IntegrityFinding, ...]:
    """Reject any file created, modified, or deleted outside `write_set` (ADR-019 §3)."""
    norm_base = {_norm_rel(k): v for k, v in base_files.items()}
    norm_cand = {_norm_rel(k): v for k, v in candidate_files.items()}
    all_paths = sorted(set(norm_base) | set(norm_cand))
    findings: list[IntegrityFinding] = []
    for path in all_paths:
        in_base = path in norm_base
        in_cand = path in norm_cand
        if in_base and in_cand and norm_base[path] == norm_cand[path]:
            continue
        if _matches_write_set(path, write_set):
            continue
        if not in_base:
            action = "created"
        elif not in_cand:
            action = "deleted"
        else:
            action = "modified"
        findings.append(
            IntegrityFinding(
                code="write_set_violation",
                path=path,
                message=f"file {action} outside task write-set",
            )
        )
    return tuple(findings)


def _module_name_from_source_path(rel_path: str, source_roots: Sequence[str]) -> str | None:
    norm = _norm_rel(rel_path)
    if not norm.endswith(".py"):
        return None
    for raw_root in source_roots:
        root = _norm_rel(raw_root).rstrip("/")
        prefix = f"{root}/" if root else ""
        if prefix and not norm.startswith(prefix):
            continue
        sub = norm[len(prefix) :]
        parts = sub[:-3].split("/")
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(p for p in parts if p)
    return None


def check_ledger(
    candidate_files: Mapping[str, bytes],
    declared_provides: Sequence[DeclaredSymbol],
    *,
    source_roots: Sequence[str] = ("src",),
) -> tuple[IntegrityFinding, ...]:
    """Verify every declared public symbol exists with the exact signature (ADR-019 §2)."""
    if not declared_provides:
        return ()
    actual: dict[str, str] = {}
    findings: list[IntegrityFinding] = []
    sources: dict[str, tuple[str, bool]] = {}
    for raw_path, data in sorted(candidate_files.items()):
        mod_name = _module_name_from_source_path(raw_path, source_roots)
        if mod_name is None:
            continue
        try:
            source = data.decode("utf-8")
            sources[mod_name] = (source, _norm_rel(raw_path).endswith("__init__.py"))
            symbols = extract_module_signatures(mod_name, source)
        except (UnicodeDecodeError, SyntaxError) as exc:
            findings.append(
                IntegrityFinding(
                    code="ledger_parse_error",
                    path=_norm_rel(raw_path),
                    message=f"could not extract signatures: {exc}",
                )
            )
            continue
        for sym in symbols:
            actual[sym.qualname] = sym.signature
    # A name a module imports from another project module is provided there too.
    actual.update(resolve_reexports(sources, actual))

    for decl in declared_provides:
        got = actual.get(decl.qualname)
        if got is None:
            findings.append(
                IntegrityFinding(
                    code="ledger_missing",
                    path=decl.qualname,
                    message=f"declared symbol missing: {decl.signature}",
                )
            )
        elif got != decl.signature:
            findings.append(
                IntegrityFinding(
                    code="ledger_signature_mismatch",
                    path=decl.qualname,
                    message=f"expected {decl.signature!r}, got {got!r}",
                )
            )
    return tuple(findings)


def _is_swallowing_body(body: Sequence[ast.stmt]) -> bool:
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue)):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            # Ellipsis (`...`) or bare string/constant literal.
            continue
        return False
    return True


def _is_broad_handler(node: ast.ExceptHandler) -> bool:
    if node.type is None:
        return False
    names = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
    return any(_dotted_name(n).rsplit(".", 1)[-1] in _BROAD_EXCEPTIONS for n in names)


def _is_trivial_fallback(body: Sequence[ast.stmt]) -> bool:
    """True when a handler body only returns or assigns a constant (no raise, no call)."""
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break)):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if isinstance(stmt, ast.Return) and (
            stmt.value is None or isinstance(stmt.value, ast.Constant)
        ):
            continue
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and isinstance(
            stmt.value, (ast.Constant, ast.List, ast.Dict, ast.Tuple)
        ):
            continue
        return False
    return True


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return ""


def _check_ast_integrity(rel_path: str, source: str) -> list[IntegrityFinding]:
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return []
    findings: list[IntegrityFinding] = []
    in_tests = is_test_dir_path(rel_path) or _basename(rel_path).startswith("test_")

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if _is_swallowing_body(node.body):
                findings.append(
                    IntegrityFinding(
                        code="swallowed_error",
                        path=rel_path,
                        message="except block silently swallows errors (pass/.../continue)",
                        lineno=node.lineno,
                    )
                )
            elif _is_broad_handler(node) and _is_trivial_fallback(node.body):
                findings.append(
                    IntegrityFinding(
                        code="swallowed_error",
                        path=rel_path,
                        message="broad except block hides the error behind a constant fallback",
                        lineno=node.lineno,
                    )
                )
            elif node.type is None:
                findings.append(
                    IntegrityFinding(
                        code="bare_except",
                        path=rel_path,
                        message="bare 'except:' clause is not allowed",
                        lineno=node.lineno,
                    )
                )

        if isinstance(node, ast.Call) and _dotted_name(node.func).rsplit(".", 1)[-1] == "suppress":
            if any(_dotted_name(a).rsplit(".", 1)[-1] in _BROAD_EXCEPTIONS for a in node.args):
                findings.append(
                    IntegrityFinding(
                        code="swallowed_error",
                        path=rel_path,
                        message="contextlib.suppress with a broad exception hides errors",
                        lineno=node.lineno,
                    )
                )

        if in_tests:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for dec in node.decorator_list:
                    name = _dotted_name(dec)
                    tail = name.rsplit(".", 1)[-1]
                    if ("pytest.mark." in name and tail in _PYTEST_MARK_SKIP_ATTRS) or (
                        "unittest." in name and tail in _UNITTEST_SKIP_ATTRS
                    ):
                        code = (
                            "xfail_test" if tail in ("xfail", "expectedFailure") else "skipped_test"
                        )
                        findings.append(
                            IntegrityFinding(
                                code=code,
                                path=rel_path,
                                message=f"test decorator {name!r} is not allowed",
                                lineno=dec.lineno,
                            )
                        )
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "pytestmark":
                        text = ast.unparse(node.value)
                        if any(f"mark.{attr}" in text for attr in _PYTEST_MARK_SKIP_ATTRS):
                            code = "xfail_test" if "mark.xfail" in text else "skipped_test"
                            findings.append(
                                IntegrityFinding(
                                    code=code,
                                    path=rel_path,
                                    message="module-level pytestmark skip/xfail is not allowed",
                                    lineno=node.lineno,
                                )
                            )
            elif isinstance(node, ast.Call):
                name = _dotted_name(node.func)
                tail = name.rsplit(".", 1)[-1]
                if (
                    name.endswith("pytest.skip")
                    or name.endswith("pytest.xfail")
                    or (name == "skip" and tail in _PYTEST_SKIP_CALLS)
                ):
                    code = "xfail_test" if tail == "xfail" else "skipped_test"
                    findings.append(
                        IntegrityFinding(
                            code=code,
                            path=rel_path,
                            message=f"call to {name!r} is not allowed in tests",
                            lineno=node.lineno,
                        )
                    )
    return findings


def _extract_comment_suppressions(source: str) -> list[tuple[int, str, str]]:
    """Return `(lineno, kind, comment_text)` for lint/type suppressions using `tokenize`."""
    hits: list[tuple[int, str, str]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok_type, tok_str, start, _, line_text in tokens:
            if tok_type != tokenize.COMMENT:
                continue
            lineno = start[0]
            if _FILE_LEVEL_NOQA_RE.match(tok_str) or _FILE_LEVEL_CONFIG_RE.match(tok_str):
                hits.append((lineno, "file_level_suppression", tok_str.strip()))
                continue
            if _LINE_SUPPRESSION_RE.search(tok_str):
                stripped_before = line_text[: start[1]].strip()
                if (
                    lineno <= 5
                    and not stripped_before
                    and ("type: ignore" in tok_str.lower() or "pyright: ignore" in tok_str.lower())
                ):
                    hits.append((lineno, "file_level_suppression", tok_str.strip()))
                else:
                    hits.append((lineno, "lint_suppression", tok_str.strip()))
    except tokenize.TokenError:
        return hits
    return hits


def check_integrity_lint(
    candidate_files: Mapping[str, bytes],
    *,
    base_files: Mapping[str, bytes] | None = None,
) -> tuple[IntegrityFinding, ...]:
    """Check Python files for skipped/xfail tests, swallowed errors, and suppressions.

    When `base_files` is provided, lint suppressions already present in the exact
    same file are ignored so pre-existing code does not trigger false alarms;
    newly added suppressions are always reported.
    """
    norm_base = {_norm_rel(k): v for k, v in base_files.items()} if base_files is not None else None
    findings: list[IntegrityFinding] = []
    for raw_path, data in sorted(candidate_files.items()):
        path = _norm_rel(raw_path)
        if not path.endswith(".py"):
            continue
        try:
            source = data.decode("utf-8")
        except UnicodeDecodeError:
            continue

        # AST rules: swallowed errors, bare except, skipped/xfail tests.
        findings.extend(_check_ast_integrity(path, source))

        # Comment suppression rules: each existing suppression covers one occurrence,
        # so copying it onto new lines is still reported.
        base_suppressions: Counter[str] = Counter()
        if norm_base is not None and path in norm_base:
            try:
                base_src = norm_base[path].decode("utf-8")
                base_suppressions = Counter(
                    c for _, _, c in _extract_comment_suppressions(base_src)
                )
            except UnicodeDecodeError:
                base_suppressions = Counter()

        for lineno, kind, comment in _extract_comment_suppressions(source):
            if kind != "file_level_suppression" and base_suppressions[comment] > 0:
                base_suppressions[comment] -= 1
                continue
            findings.append(
                IntegrityFinding(
                    code=kind,
                    path=path,
                    message=f"disallowed suppression comment: {comment}",
                    lineno=lineno,
                )
            )
    return tuple(findings)


def _module_name_at(rel_path: str, root: str) -> str | None:
    """Top-level importable module name `rel_path` defines directly under `root`."""
    prefix = f"{root}/" if root else ""
    if prefix and not rel_path.startswith(prefix):
        return None
    sub = rel_path[len(prefix) :]
    if not sub:
        return None
    head, sep, _ = sub.partition("/")
    if sep:
        # A directory: it is importable as a package if it holds any Python file.
        return head if sub.endswith(_IMPORTABLE_SUFFIXES) else None
    if not head.endswith(_IMPORTABLE_SUFFIXES):
        return None
    return head.split(".", 1)[0]


def check_module_shadowing(
    candidate_files: Mapping[str, bytes],
    *,
    source_roots: Sequence[str],
    reserved_modules: Sequence[str],
    exempt_paths: Sequence[str] = (),
) -> tuple[IntegrityFinding, ...]:
    """Reject candidate modules that would shadow the standard library or ARK's tools.

    Checks the workspace root and every pack source root, which are the directories
    that reach `sys.path` during checks.
    """
    reserved = (
        frozenset(sys.stdlib_module_names) | _EXTRA_STDLIB_NAMES | frozenset(reserved_modules)
    )
    exempt = {_norm_rel(p) for p in exempt_paths}
    roots = ("", *(_norm_rel(r).rstrip("/") for r in source_roots))
    reported: set[tuple[str, str]] = set()
    findings: list[IntegrityFinding] = []
    for raw_path in sorted(candidate_files):
        path = _norm_rel(raw_path)
        if path in exempt:
            continue
        for root in roots:
            name = _module_name_at(path, root)
            if name is None or name not in reserved or (root, name) in reported:
                continue
            reported.add((root, name))
            where = f"{root}/" if root else "the workspace root"
            findings.append(
                IntegrityFinding(
                    code="module_shadowing",
                    path=path,
                    message=f"module {name!r} in {where} would shadow a standard or tool module",
                )
            )
    return tuple(findings)


def _tamper_reasons(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] in _TAMPER_IMPORTS:
                    hits.append((line, f"imports {alias.name!r}"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 0 and mod.split(".", 1)[0] in _TAMPER_IMPORTS:
                hits.append((line, f"imports from {mod!r}"))
            if mod == "sys" and any(f"sys.{a.name}" in _TAMPER_DOTTED for a in node.names):
                hits.append((line, "imports an interpreter hook from 'sys'"))
            if mod == "os" and any(a.name == "_exit" for a in node.names):
                hits.append((line, "imports 'os._exit'"))
        elif isinstance(node, ast.Attribute):
            dotted = _dotted_name(node)
            if dotted in _TAMPER_DOTTED:
                hits.append((line, f"uses {dotted!r}"))
            elif node.attr in _TAMPER_ATTRS:
                hits.append((line, f"uses attribute {node.attr!r}"))
        elif isinstance(node, ast.Name) and node.id in _TAMPER_NAMES:
            hits.append((line, f"uses {node.id!r}"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for marker in _TAMPER_STRINGS:
                if marker in node.value:
                    hits.append((line, f"names {marker!r} in a string"))
                    break
    return hits


def check_harness_tampering(
    candidate_files: Mapping[str, bytes],
    *,
    exempt_paths: Sequence[str] = (),
) -> tuple[IntegrityFinding, ...]:
    """Flag candidate code that reaches into the test harness or the interpreter (S3.3).

    `exempt_paths` are ARK's own protected files (its tests and conftest), which
    may import pytest legitimately.
    """
    exempt = {_norm_rel(p) for p in exempt_paths}
    findings: list[IntegrityFinding] = []
    for raw_path, data in sorted(candidate_files.items()):
        path = _norm_rel(raw_path)
        if path in exempt or not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(data.decode("utf-8"), filename=path)
        except (UnicodeDecodeError, SyntaxError):
            findings.append(
                IntegrityFinding(
                    code="harness_tampering",
                    path=path,
                    message="file could not be parsed, so it cannot be checked for tampering",
                )
            )
            continue
        for lineno, reason in sorted(set(_tamper_reasons(tree))):
            findings.append(
                IntegrityFinding(
                    code="harness_tampering",
                    path=path,
                    message=f"candidate code {reason}; test-harness access is not allowed",
                    lineno=lineno,
                )
            )
    return tuple(findings)


def check_secrets(
    candidate_files: Mapping[str, bytes],
    *,
    base_files: Mapping[str, bytes] | None = None,
) -> tuple[IntegrityFinding, ...]:
    """Scan added or modified text files for secrets using `ark.domain.redaction.find_secrets`."""
    norm_base = {_norm_rel(k): v for k, v in base_files.items()} if base_files is not None else None
    findings: list[IntegrityFinding] = []
    for raw_path, data in sorted(candidate_files.items()):
        path = _norm_rel(raw_path)
        if norm_base is not None and norm_base.get(path) == data:
            continue
        if b"\x00" in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        kinds = find_secrets(text)
        if kinds:
            findings.append(
                IntegrityFinding(
                    code="secret_detected",
                    path=path,
                    message=f"potential secret detected: {', '.join(kinds)}",
                )
            )
    return tuple(findings)


__all__ = [
    "DeclaredSymbol",
    "IntegrityFinding",
    "check_harness_tampering",
    "check_integrity_lint",
    "check_ledger",
    "check_module_shadowing",
    "check_secrets",
    "check_write_set",
    "enforce_protected_files",
    "is_check_config_path",
    "is_conftest_path",
    "is_protected_path",
    "is_startup_hijack_path",
    "is_test_dir_path",
    "strip_untrusted_startup_files",
]
