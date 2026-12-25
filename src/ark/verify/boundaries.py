"""Module boundaries from the approved design, enforced on every task (S4.3, FR-46).

Reads Python source with the standard library `ast` module and never runs
it. A file inside a design module may import its own module, the modules its
rule allows, and anything that is not one of ours (standard library and
packages). Anything else is a `module_boundary` finding, which fails the
task. Relative imports and literal `importlib.import_module` / `__import__`
calls are resolved too.

Files that belong to no design module (tests, the package's own
`__init__.py`, scripts) are not restricted; the design decides what is a module.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping, Sequence

from ark.domain.design import BoundaryRules

from .integrity import IntegrityFinding

CODE = "module_boundary"


def module_name(path: str, source_roots: Sequence[str]) -> tuple[str, bool] | None:
    """The dotted module name of a `.py` file under a source root, and whether it is a package."""
    if not path.endswith(".py"):
        return None
    for root in source_roots:
        prefix = root.strip("/") + "/"
        if path.startswith(prefix):
            parts = path[len(prefix) : -3].split("/")
            if parts[-1] == "__init__":
                return ".".join(parts[:-1]), True
            return ".".join(parts), False
    return None


def _imports(tree: ast.Module, here: str, is_package: bool) -> Iterator[tuple[str, int]]:
    """Dotted names this module imports, with line numbers."""
    base_parts = here.split(".") if is_package else here.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(base_parts) - (node.level - 1)
                if keep < 0:
                    continue
                anchor = ".".join(base_parts[:keep])
                mod = f"{anchor}.{node.module}" if node.module and anchor else node.module or anchor
            else:
                mod = node.module or ""
            for alias in node.names:
                yield (f"{mod}.{alias.name}" if alias.name != "*" else mod), node.lineno
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if name in ("import_module", "__import__") and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    yield first.value, node.lineno


def check_boundaries(
    files: Mapping[str, bytes], rules: BoundaryRules, *, source_roots: Sequence[str]
) -> list[IntegrityFinding]:
    """Every import that crosses a boundary the design does not allow."""
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        named = module_name(path, source_roots)
        if named is None:
            continue
        here, is_package = named
        owner = rules.owner(here)
        if owner is None:
            continue
        try:
            tree = ast.parse(data.decode("utf-8", errors="replace"), filename=path)
        except SyntaxError:
            continue  # the build and lint stages report it
        for target, line in _imports(tree, here, is_package):
            other = rules.owner(target)
            if other is None or other.name == owner.name or other.name in owner.may_import:
                continue
            allowed = ", ".join(owner.may_import) or "no other module"
            findings.append(
                IntegrityFinding(
                    CODE,
                    path,
                    f"module {owner.name!r} imports {target!r} from module {other.name!r}; "
                    f"the approved design allows {allowed}",
                    line,
                )
            )
    return findings


__all__ = ["CODE", "check_boundaries", "module_name"]
