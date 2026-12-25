"""Enforce ARK module import boundaries from ARCHITECTURE.md section 3."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ALLOWED_IMPORTS: dict[str, set[str]] = {
    "domain": set(),
    "agent": {"domain"},
    "verify": {"domain"},
    "app": {"domain", "agent", "verify"},
    "adapters": {"domain"},
    "web": {"app", "domain"},
    "cli": {"app", "web", "domain"},
}


def _module_parts(src_root: Path, file_path: Path) -> tuple[list[str], list[str]]:
    """Return (module_parts, package_parts) relative to src_root."""
    rel = file_path.relative_to(src_root)
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        pkg = parts[:-1]
        return pkg, pkg
    return parts, parts[:-1]


def _resolve_relative(pkg_parts: list[str], level: int, module: str | None) -> list[str]:
    if level == 0:
        return module.split(".") if module else []
    up = level - 1
    if up > len(pkg_parts):
        return []
    base = pkg_parts[: len(pkg_parts) - up]
    return [*base, *module.split(".")] if module else base


def _check_target(
    rel_file: str,
    lineno: int,
    parts: list[str],
    layer: str | None,
    target: list[str],
) -> str | None:
    if len(target) < 2 or target[0] != "ark":
        return None
    target_layer = target[1]
    if layer is None:
        return f"{rel_file}:{lineno}: ark/__init__.py must not import '{'.'.join(target)}'"
    if target_layer == layer:
        if layer == "adapters" and len(parts) >= 3 and len(target) >= 3 and parts[2] != target[2]:
            return f"{rel_file}:{lineno}: cross-adapter import '{'.'.join(target)}' is forbidden"
        return None
    if layer == "cli" and target_layer == "adapters":
        if rel_file == "src/ark/cli/bootstrap.py":
            return None
        return f"{rel_file}:{lineno}: only cli/bootstrap.py may import adapters"
    if target_layer not in ALLOWED_IMPORTS[layer]:
        return f"{rel_file}:{lineno}: '{layer}' must not import '{'.'.join(target)}'"
    return None


def _importlib_target(node: ast.Call, pkg_parts: list[str]) -> list[str] | None:
    func = node.func
    is_import_module = (isinstance(func, ast.Name) and func.id == "import_module") or (
        isinstance(func, ast.Attribute)
        and func.attr == "import_module"
        and isinstance(func.value, ast.Name)
        and func.value.id == "importlib"
    )
    if not is_import_module:
        return None

    name_node: ast.expr | None = node.args[0] if node.args else None
    pkg_node: ast.expr | None = node.args[1] if len(node.args) > 1 else None
    for kw in node.keywords:
        if kw.arg == "name":
            name_node = kw.value
        elif kw.arg == "package":
            pkg_node = kw.value

    if not isinstance(name_node, ast.Constant) or not isinstance(name_node.value, str):
        return None
    mod_name = name_node.value
    if mod_name.startswith("."):
        base_pkg = (
            pkg_node.value.split(".")
            if isinstance(pkg_node, ast.Constant) and isinstance(pkg_node.value, str)
            else pkg_parts
        )
        stripped = mod_name.lstrip(".")
        level = len(mod_name) - len(stripped)
        return _resolve_relative(base_pkg, level, stripped or None)
    return mod_name.split(".")


def check_tree(repo_root: Path) -> list[str]:
    """Return a list of boundary violation messages under repo_root."""
    violations: list[str] = []
    packs_dir = repo_root / "packs"
    if packs_dir.exists():
        for py_file in sorted(packs_dir.rglob("*.py")):
            violations.append(f"{py_file.relative_to(repo_root)}: packs must not contain Python")

    src_root = repo_root / "src"
    ark_root = src_root / "ark"
    if not ark_root.exists():
        return violations

    for py_file in sorted(ark_root.rglob("*.py")):
        parts, pkg_parts = _module_parts(src_root, py_file)
        if not parts or parts[0] != "ark":
            continue
        layer: str | None = None
        if len(parts) >= 2:
            layer = parts[1]
            if layer not in ALLOWED_IMPORTS:
                violations.append(f"{py_file.relative_to(repo_root)}: unknown ARK layer '{layer}'")
                continue

        rel_file = py_file.relative_to(repo_root).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel_file)
        for node in ast.walk(tree):
            targets: list[list[str]] = []
            if isinstance(node, ast.Import):
                targets = [alias.name.split(".") for alias in node.names]
                lineno = node.lineno
            elif isinstance(node, ast.ImportFrom):
                base = _resolve_relative(pkg_parts, node.level, node.module)
                if base == ["ark"] or (len(base) == 2 and base[:2] == ["ark", "adapters"]):
                    targets = [[*base, alias.name] for alias in node.names]
                elif base:
                    targets = [base]
                lineno = node.lineno
            elif isinstance(node, ast.Call):
                dyn = _importlib_target(node, pkg_parts)
                if dyn is None:
                    continue
                targets = [dyn]
                lineno = node.lineno
            else:
                continue

            for target in targets:
                err = _check_target(rel_file, lineno, parts, layer, target)
                if err is not None:
                    violations.append(err)

    return violations


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    violations = check_tree(repo_root)
    if violations:
        for item in violations:
            print(f"IMPORT BOUNDARY VIOLATION: {item}", file=sys.stderr)
        return 1
    print("Import boundary check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
