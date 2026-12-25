"""Stdlib AST public-signature extractor for the interface ledger (S3.1, ADR-019).

Reads accepted Python source files with the standard library `ast` module and
emits canonical public signatures (functions, classes, dataclass fields,
methods, properties, and constants). Never executes analyzed code.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SymbolKind = Literal["function", "class", "method", "property", "constant"]


@dataclass(frozen=True)
class PublicSymbol:
    """One public symbol extracted from a Python module via `ast`."""

    qualname: str
    kind: SymbolKind
    signature: str
    lineno: int


def _ann(node: ast.expr) -> str:
    """An annotation in canonical form: a quoted forward reference is unquoted.

    `def f(t: 'RateTable')` and `def f(t: RateTable)` declare the same
    interface, so they must give the same ledger signature. Strings inside
    `Literal[...]` are values and keep their quotes.
    """
    return ast.unparse(_Unquote().visit(copy.deepcopy(node)))


class _Unquote(ast.NodeTransformer):
    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        head = node.value
        if (isinstance(head, ast.Name) and head.id == "Literal") or (
            isinstance(head, ast.Attribute) and head.attr == "Literal"
        ):
            return node
        return self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        if isinstance(node.value, str):
            try:
                return self.visit(ast.parse(node.value, mode="eval").body)
            except SyntaxError:
                return node
        return node


def _extract_dunder_all(tree: ast.Module) -> set[str] | None:
    """Return literal `__all__` names when present as a list/tuple of strings."""
    for node in tree.body:
        target_name: str | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t = node.targets[0]
            if isinstance(t, ast.Name) and t.id == "__all__":
                target_name = "__all__"
                value = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
        ):
            target_name = "__all__"
            value = node.value
        if target_name is None or value is None:
            continue
        if isinstance(value, (ast.List, ast.Tuple)):
            names: set[str] = set()
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    names.add(elt.value)
                else:
                    return None
            return names
    return None


def _is_dataclass(cls: ast.ClassDef) -> bool:
    for dec in cls.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "dataclass":
            return True
        if isinstance(dec, ast.Call):
            fn = dec.func
            if isinstance(fn, ast.Name) and fn.id == "dataclass":
                return True
            if isinstance(fn, ast.Attribute) and fn.attr == "dataclass":
                return True
        if isinstance(dec, ast.Attribute) and dec.attr == "dataclass":
            return True
    return False


def _is_property(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(dec, ast.Name) and dec.id == "property" for dec in fn.decorator_list)


def _format_args(args: ast.arguments, *, drop_first: bool = False) -> str:
    posonly = list(args.posonlyargs)
    regular = list(args.args)
    defaults = list(args.defaults)
    all_pos = posonly + regular
    default_offset = len(all_pos) - len(defaults)

    parts: list[str] = []
    start_idx = 1 if drop_first and all_pos else 0

    def fmt_arg(arg: ast.arg, default: ast.expr | None) -> str:
        s = arg.arg
        if arg.annotation is not None:
            s += f": {_ann(arg.annotation)}"
        if default is not None:
            s += f" = {ast.unparse(default)}"
        return s

    for i in range(start_idx, len(all_pos)):
        default = defaults[i - default_offset] if i >= default_offset else None
        parts.append(fmt_arg(all_pos[i], default))
        if posonly and i == len(posonly) - 1:
            parts.append("/")

    if args.vararg is not None:
        v = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            v += f": {_ann(args.vararg.annotation)}"
        parts.append(v)
    elif args.kwonlyargs:
        parts.append("*")

    for kw, kw_default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        parts.append(fmt_arg(kw, kw_default))

    if args.kwarg is not None:
        k = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            k += f": {_ann(args.kwarg.annotation)}"
        parts.append(k)

    return ", ".join(parts)


def _format_callable(
    qualname: str,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    drop_first: bool = False,
) -> str:
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    sig = f"{prefix}{qualname}({_format_args(node.args, drop_first=drop_first)})"
    if node.returns is not None:
        sig += f" -> {_ann(node.returns)}"
    return sig


def _format_class_header(module_name: str, cls: ast.ClassDef) -> str:
    qualname = f"{module_name}.{cls.name}" if module_name else cls.name
    if _is_dataclass(cls):
        fields: list[str] = []
        for stmt in cls.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name.startswith("_"):
                    continue
                f = f"{name}: {_ann(stmt.annotation)}"
                if stmt.value is not None:
                    f += f" = {ast.unparse(stmt.value)}"
                fields.append(f)
        return f"{qualname}({', '.join(fields)})"
    if cls.bases:
        bases = ", ".join(ast.unparse(b) for b in cls.bases)
        return f"{qualname}({bases})"
    return qualname


def _module_name_from_rel(rel_py: Path, package_prefix: str) -> str:
    parts = list(rel_py.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if package_prefix:
        parts = [package_prefix, *parts]
    return ".".join(parts)


def extract_module_signatures(module_name: str, source: str) -> tuple[PublicSymbol, ...]:
    """Extract sorted public symbols from a single Python module's source text."""
    tree = ast.parse(source, filename=module_name or "<module>")
    dunder_all = _extract_dunder_all(tree)
    symbols: list[PublicSymbol] = []

    def is_exported(name: str) -> bool:
        if dunder_all is not None:
            return name in dunder_all
        return not name.startswith("_")

    def qn(name: str) -> str:
        return f"{module_name}.{name}" if module_name else name

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not is_exported(node.name):
                continue
            symbols.append(
                PublicSymbol(
                    qualname=qn(node.name),
                    kind="function",
                    signature=_format_callable(qn(node.name), node),
                    lineno=node.lineno,
                )
            )
        elif isinstance(node, ast.ClassDef):
            if not is_exported(node.name):
                continue
            cls_qn = qn(node.name)
            symbols.append(
                PublicSymbol(
                    qualname=cls_qn,
                    kind="class",
                    signature=_format_class_header(module_name, node),
                    lineno=node.lineno,
                )
            )
            for stmt in node.body:
                if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if stmt.name.startswith("_"):
                    continue
                member_qn = f"{cls_qn}.{stmt.name}"
                if _is_property(stmt):
                    ret = f" -> {_ann(stmt.returns)}" if stmt.returns is not None else ""
                    symbols.append(
                        PublicSymbol(
                            qualname=member_qn,
                            kind="property",
                            signature=f"{member_qn}{ret} (property)",
                            lineno=stmt.lineno,
                        )
                    )
                else:
                    is_static = any(
                        isinstance(d, ast.Name) and d.id == "staticmethod"
                        for d in stmt.decorator_list
                    )
                    symbols.append(
                        PublicSymbol(
                            qualname=member_qn,
                            kind="method",
                            signature=_format_callable(member_qn, stmt, drop_first=not is_static),
                            lineno=stmt.lineno,
                        )
                    )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            if name == "__all__" or not is_exported(name):
                continue
            symbols.append(
                PublicSymbol(
                    qualname=qn(name),
                    kind="constant",
                    signature=f"{qn(name)}: {_ann(node.annotation)}",
                    lineno=node.lineno,
                )
            )
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                name = target.id
                if name == "__all__" or not is_exported(name) or not name.isupper():
                    continue
                symbols.append(
                    PublicSymbol(
                        qualname=qn(name),
                        kind="constant",
                        signature=qn(name),
                        lineno=node.lineno,
                    )
                )

    return tuple(symbols)


def extract_tree_signatures(src_root: Path, package_prefix: str = "") -> tuple[PublicSymbol, ...]:
    """Extract public symbols for every `*.py` file under `src_root`, sorted by path."""
    if not src_root.is_dir():
        return ()
    results: list[PublicSymbol] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root)
        mod_name = _module_name_from_rel(rel, package_prefix)
        source = py_file.read_text(encoding="utf-8")
        results.extend(extract_module_signatures(mod_name, source))
    return tuple(results)


def resolve_reexports(
    sources: Mapping[str, tuple[str, bool]], signatures: Mapping[str, str]
) -> dict[str, str]:
    """Signatures for names a module re-exports from another project module.

    `sources` maps a module name to (its source, whether it is a package's
    `__init__`). `from kvstore.store import Store` in `kvstore/__init__.py`
    makes `kvstore.Store` (and its methods) the same interface as
    `kvstore.store.Store`, so a plan may declare it there.
    """
    out: dict[str, str] = {}
    for module, (source, is_package) in sources.items():
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        package = module if is_package else module.rpartition(".")[0]
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.level:
                base = package.split(".") if package else []
                if node.level > 1:
                    base = base[: len(base) - (node.level - 1)]
                origin = ".".join([*base, *([node.module] if node.module else [])])
            else:
                origin = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                source_name = f"{origin}.{alias.name}"
                target = f"{module}.{alias.asname or alias.name}"
                for qual, sig in signatures.items():
                    if qual == source_name or qual.startswith(source_name + "."):
                        new_qual = target + qual[len(source_name) :]
                        if new_qual not in signatures and sig.startswith(qual):
                            out[new_qual] = new_qual + sig[len(qual) :]
    return out


__all__ = [
    "PublicSymbol",
    "SymbolKind",
    "extract_module_signatures",
    "extract_tree_signatures",
    "resolve_reexports",
]
