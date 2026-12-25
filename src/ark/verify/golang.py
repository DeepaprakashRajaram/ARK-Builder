"""Reading Go source for the ledger, boundaries and placeholders (B9a). Host-side, no Go needed.

- **Modules:** a package is a folder under a source root: `src/books/core/*.go`
  is the module `books.core`. `_test.go` files are no module.
- **Exported names** (capitalised), each with a normalized signature:
  `func Sum(xs []float64) float64`, methods with their receiver
  (`books.core.Shelf.Add` is `func (s *Shelf) Add(title string) error`), types
  with their definition, and constants and variables with their type.
- **Imports:** a project import is `<module>/src/books/core`, which is
  `books.core`.
- **Placeholders:** every function body becomes a panic (`ARK placeholder`) or,
  for the trivial variant, returns zero values, so tests must fail first.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .ledger import PublicSymbol, SymbolKind

PLACEHOLDER_MESSAGE = "ARK placeholder: not built yet"


def go_module_of(source_roots: Sequence[str] = ("src",)) -> Callable[[str], str | None]:
    """Path -> module (the package folder, dotted), or None for tests and other files."""
    roots = [r.strip("/") for r in source_roots]

    def module_of(path: str) -> str | None:
        p = path.replace("\\", "/")
        if not p.endswith(".go") or p.endswith("_test.go"):
            return None
        for root in roots:
            if p.startswith(root + "/"):
                parts = p[len(root) + 1 :].split("/")[:-1]
                if parts and all(re.fullmatch(r"[a-z][a-z0-9_]*", x) for x in parts):
                    return ".".join(parts)
        return None

    return module_of


def strip_comments(source: str, *, strings: bool = False) -> str:
    """The source with comments blanked (newlines kept).

    Strings and runes are left intact, or with `strings`, blanked inside their
    quotes too: the cheat checks read code only, never what a string says.
    """
    out: list[str] = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        if source.startswith("//", i):
            j = source.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
        elif source.startswith("/*", i):
            j = source.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append(re.sub(r"[^\n]", " ", source[i:j]))
            i = j
        elif c in "\"'`":
            j = _string_end(source, i)
            text = source[i:j]
            if strings and len(text) >= 2:
                text = text[0] + re.sub(r"[^\n]", " ", text[1:-1]) + text[-1]
            out.append(text)
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def go_comments(source: str) -> list[tuple[int, str]]:
    """(line, text) of each `//` comment, for the cheat checks."""
    found: list[tuple[int, str]] = []
    code = source
    for m in re.finditer(r"//[^\n]*", code):
        before = code[: m.start()]
        if before.count('"') % 2 or before.count("`") % 2:
            continue
        found.append((before.count("\n") + 1, m.group(0)))
    return found


def _string_end(source: str, start: int) -> int:
    quote = source[start]
    i = start + 1
    while i < len(source):
        c = source[i]
        if c == "\\" and quote != "`":
            i += 2
            continue
        if c == quote:
            return i + 1
        if c == "\n" and quote != "`":
            return i
        i += 1
    return len(source)


def _match(source: str, start: int) -> int:
    """The index after the bracket that closes the one at `start`."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack = [pairs[source[start]]]
    i = start + 1
    while i < len(source) and stack:
        c = source[i]
        if c in "\"'`":
            i = _string_end(source, i)
            continue
        if c in pairs:
            stack.append(pairs[c])
        elif c == stack[-1]:
            stack.pop()
        i += 1
    return i


def normalize(text: str) -> str:
    """One canonical form for a declaration, however it is laid out.

    Line breaks separate fields (`;`), brackets take no spaces around them, and a
    trailing comma or separator is dropped, so `Sum(xs []float64) float64` and
    the same signature over several lines compare equal.
    """
    text = re.sub(r"[ \t]*\n\s*", ";", text.strip())
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s*;\s*", ";", text)
    text = re.sub(r";+", ";", text)
    text = re.sub(r"([(\[{,]);", r"\1", text)
    text = re.sub(r";([)\]}])", r"\1", text)
    text = re.sub(r"\s*([()\[\]{}])\s*", r"\1", text)
    text = re.sub(r"\s*,\s*", ",", text)
    text = re.sub(r",([)\]}])", r"\1", text)  # a trailing comma is layout
    return text.strip(" ;").replace(";", "; ").replace(",", ", ")


@dataclass(frozen=True)
class _Func:
    name: str
    receiver: str  # "" or the receiver type, without `*`
    head: str  # `func (r *T) Name(params) results`, normalized
    body_start: int  # index of the body's `{`, or -1 for a declaration without a body
    body_end: int
    results: str  # the results text: "", "int", "(int, error)", "(n int, err error)"
    start: int = 0  # where `func` starts


_FUNC = re.compile(r"(?m)^func\s*")


def _funcs(code: str) -> list[_Func]:
    out: list[_Func] = []
    for m in _FUNC.finditer(code):
        i = m.end()
        receiver = ""
        if i < len(code) and code[i] == "(":
            end = _match(code, i)
            recv = code[i + 1 : end - 1].split()
            receiver = recv[-1].lstrip("*").split("[")[0] if recv else ""
            i = end
            while i < len(code) and code[i].isspace():
                i += 1
        name_m = re.match(r"[A-Za-z_]\w*", code[i:])
        if name_m is None:
            continue
        name = name_m.group(0)
        i += len(name)
        if i < len(code) and code[i] == "[":  # type parameters
            i = _match(code, i)
        if i >= len(code) or code[i] != "(":
            continue
        params_end = _match(code, i)
        j = params_end
        depth = 0
        while j < len(code):
            c = code[j]
            if c in "([":
                depth += 1
            elif c in ")]":
                depth -= 1
            elif (
                c == "{"
                and depth == 0
                and not code[params_end:j].rstrip().endswith(("struct", "interface"))
            ):
                break
            elif c == "\n" and depth == 0:
                break
            elif c == "{":
                j = _match(code, j)
                continue
            j += 1
        results = code[params_end:j].strip()
        head = normalize(code[m.start() : j])
        if j < len(code) and code[j] == "{":
            out.append(_Func(name, receiver, head, j, _match(code, j), results, m.start()))
        else:
            out.append(_Func(name, receiver, head, -1, j, results, m.start()))
    return out


_GROUP = re.compile(r"(?m)^(type|const|var)\s*\(")
_SINGLE = re.compile(r"(?m)^(type|const|var)\s+([A-Za-z_]\w*)")


def _specs(code: str) -> list[tuple[str, str, str]]:
    """(keyword, name, the spec text) for each top-level type, const and var."""
    out: list[tuple[str, str, str]] = []
    covered: list[tuple[int, int]] = []
    for m in _GROUP.finditer(code):
        start = m.end() - 1
        end = _match(code, start)
        covered.append((m.start(), end))
        body = code[start + 1 : end - 1]
        i = 0
        while i < len(body):
            line_m = re.match(r"\s*([A-Za-z_]\w*)", body[i:])
            if line_m is None:
                break
            name = line_m.group(1)
            j = i + line_m.end()
            while j < len(body) and body[j] != "\n":
                if body[j] in "({[":
                    j = _match(body, j)
                    continue
                j += 1
            out.append((m.group(1), name, body[i + line_m.start(1) : j]))
            i = j + 1
    for m in _SINGLE.finditer(code):
        if any(a <= m.start() < b for a, b in covered):
            continue
        j = m.end()
        while j < len(code) and code[j] != "\n":
            if code[j] in "({[":
                j = _match(code, j)
                continue
            j += 1
        out.append((m.group(1), m.group(2), code[m.start(2) : j]))
    return out


def _exported(name: str) -> bool:
    return name[:1].isupper()


def extract_go_signatures(module: str, source: str) -> tuple[PublicSymbol, ...]:
    """Every exported name in one Go file, with its normalized signature."""
    code = strip_comments(source)
    symbols: list[PublicSymbol] = []
    for f in _funcs(code):
        if not _exported(f.name) or (f.receiver and not _exported(f.receiver)):
            continue
        qual = f"{module}.{f.receiver}.{f.name}" if f.receiver else f"{module}.{f.name}"
        kind: SymbolKind = "method" if f.receiver else "function"
        line = code.count("\n", 0, f.body_end) + 1
        symbols.append(PublicSymbol(qual, kind, f"{module}: {f.head}", line))
    for keyword, name, spec in _specs(code):
        if not _exported(name):
            continue
        text = normalize(spec)
        if keyword in ("const", "var"):
            text = normalize(spec.split("=", 1)[0]) if "=" in spec else text
        kind = "class" if keyword == "type" else "constant"
        symbols.append(PublicSymbol(f"{module}.{name}", kind, f"{module}: {keyword} {text}", 0))
    return tuple(symbols)


def go_decl_blocks(source: str) -> list[tuple[str, str]]:
    """(name, its declaration's text) for each top-level func, type, const and var.

    A method's name is `Type.Name`. The placeholders use it to add only what a
    file still lacks.
    """
    code = strip_comments(source)
    blocks = [
        (f"{f.receiver}.{f.name}" if f.receiver else f.name, source[f.start : f.body_end])
        for f in _funcs(code)
    ]
    blocks += [(name, f"{keyword} {spec}") for keyword, name, spec in _specs(code)]
    return blocks


def go_import_specifiers(source: str) -> list[str]:
    """Each imported path, in order."""
    code = strip_comments(source)
    paths: list[str] = []
    for m in re.finditer(r"(?m)^import\s*\(([^)]*)\)", code):
        paths += re.findall(r'"([^"]+)"', m.group(1))
    paths += re.findall(r'(?m)^import\s+(?:[A-Za-z_.]\w*\s+)?"([^"]+)"', code)
    return paths


def resolve_go_import(path: str, project: str, source_root: str = "src") -> str | None:
    """`tally/src/books/core` -> `books.core` (None for the standard library and others)."""
    prefix = f"{project}/{source_root}/"
    return path[len(prefix) :].replace("/", ".") if path.startswith(prefix) else None


def _zero_returns(results: str) -> str:
    """The body that returns zero values for `results` (named results: a bare return)."""
    text = results.strip()
    if not text:
        return "return"
    if text.startswith("("):
        inner = text[1:-1]
        parts = _split_top(inner)
        named = all(
            len(p.split()) >= 2 and not p.split()[0].startswith(("*", "[", "map", "func", "chan"))
            for p in parts
        )
        if named and parts:
            return "return"
        types = parts
    else:
        types = [text]
    lines = [f"var r{i} {t.strip()}" for i, t in enumerate(types)]
    return "; ".join(lines) + "; return " + ", ".join(f"r{i}" for i in range(len(types)))


def _split_top(text: str) -> list[str]:
    parts: list[str] = []
    depth, start = 0, 0
    for i, c in enumerate(text):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    if text[start:].strip():
        parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def go_placeholder(stub: str, *, trivial: bool = False) -> str:
    """The stub with a body for every function: a panic, or (trivial) zero values."""
    code = strip_comments(stub)
    out: list[str] = []
    last = 0
    for f in _funcs(code):
        body = _zero_returns(f.results) if trivial else f'panic("{PLACEHOLDER_MESSAGE}")'
        if f.body_start == -1:
            out.append(stub[last : f.body_end].rstrip())
            out.append(" {\n\t" + body.replace("; ", "\n\t") + "\n}")
            last = f.body_end
        else:
            out.append(stub[last : f.body_start])
            out.append("{\n\t" + body.replace("; ", "\n\t") + "\n}")
            last = f.body_end
    out.append(stub[last:])
    return "".join(out)


__all__ = [
    "PLACEHOLDER_MESSAGE",
    "extract_go_signatures",
    "go_comments",
    "go_decl_blocks",
    "go_import_specifiers",
    "go_module_of",
    "go_placeholder",
    "normalize",
    "resolve_go_import",
    "strip_comments",
]
