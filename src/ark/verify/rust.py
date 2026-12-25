"""Reading Rust source for the ledger, boundaries and placeholders (B9b). Host-side, no Rust needed.

- **Modules:** `src/books/core.rs` (or `src/books/core/mod.rs`) is the module
  `books.core`; `src/lib.rs` and `src/main.rs` are the crate root (no module).
- **Public names** (`pub`, not `pub(crate)`), each with a normalized
  signature: functions, structs, enums, traits, type aliases, constants and
  statics, and the `pub fn` methods of inherent `impl Type` blocks
  (`books.core.Shelf.add`).
- **Imports:** `use crate::books::core` (inside the crate) and
  `use <crate>::books::core` (in tests) name the module `books.core`.
- **Placeholders:** every function without a body gets one: `todo!(...)`, or,
  for the trivial variant, an empty value (`Default::default()`, `Ok(...)`,
  `None`, nothing for `()`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .ledger import PublicSymbol, SymbolKind

PLACEHOLDER_MESSAGE = "ARK placeholder: not built yet"
_IDENT = re.compile(r"[a-z][a-z0-9_]*")


def rust_module_of(source_roots: Sequence[str] = ("src",)) -> Callable[[str], str | None]:
    """Path -> module (dotted), or None for the crate root, tests and other files."""
    roots = [r.strip("/") for r in source_roots]

    def module_of(path: str) -> str | None:
        p = path.replace("\\", "/")
        if not p.endswith(".rs"):
            return None
        for root in roots:
            if not p.startswith(root + "/"):
                continue
            parts = p[len(root) + 1 : -len(".rs")].split("/")
            if parts[-1] == "mod":
                parts = parts[:-1]
            if parts in (["lib"], ["main"]) or not parts:
                return None
            if parts[0] == "bin" or not all(_IDENT.fullmatch(x) for x in parts):
                return None
            return ".".join(parts)
        return None

    return module_of


def _string_end(source: str, start: int) -> int:
    """The end of the string, raw string or char literal at `start` (or start+1 for a lifetime)."""
    if source[start] == "'":
        m = re.match(r"'(?:\\.|[^\\'\n])'", source[start:])
        return start + (m.end() if m else 1)
    i = start
    if source[i] in "rb":
        hashes = re.match(r"b?r(#*)\"", source[i:])
        if hashes:
            close = '"' + hashes.group(1)
            end = source.find(close, i + hashes.end())
            return len(source) if end == -1 else end + len(close)
        i += 1  # b"..."
    i += 1
    while i < len(source):
        if source[i] == "\\":
            i += 2
            continue
        if source[i] == '"':
            return i + 1
        i += 1
    return len(source)


def strip_comments(source: str, *, strings: bool = False) -> str:
    """The source with comments blanked (newlines kept; nested block comments too).

    With `strings`, string and char contents are blanked as well, so the cheat
    checks read code only.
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
            depth, j = 1, i + 2
            while j < n and depth:
                if source.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif source.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            out.append(re.sub(r"[^\n]", " ", source[i:j]))
            i = j
        elif c == '"' or (
            c in "rb" and re.match(r'b?r#*"|b"', source[i:]) and not _word_before(source, i)
        ):
            j = _string_end(source, i)
            text = source[i:j]
            if strings:
                text = re.sub(r"[^\n\"]", " ", text)
            out.append(text)
            i = j
        elif c == "'":
            j = _string_end(source, i)
            text = source[i:j]
            out.append(re.sub(r"[^\n']", " ", text) if strings and j - i > 1 else text)
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _word_before(source: str, i: int) -> bool:
    return i > 0 and (source[i - 1].isalnum() or source[i - 1] == "_")


def _match(source: str, start: int) -> int:
    """The index after the bracket closing the one at `start` (`<>` not counted)."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack = [pairs[source[start]]]
    i = start + 1
    while i < len(source) and stack:
        ch = source[i]
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch == stack[-1]:
            stack.pop()
        i += 1
    return i


def normalize(text: str) -> str:
    """One canonical form for a declaration, however it is laid out."""
    text = re.sub(r"\s+", " ", text.strip())
    text = re.sub(r"\s*([()\[\]{}<>,;:&*])\s*", r"\1", text)
    text = re.sub(r",([)\]}>])", r"\1", text)  # a trailing comma is layout
    text = re.sub(r";}", "}", text)
    text = text.replace("->", " -> ").replace(",", ", ").replace(";", "; ")
    text = re.sub(r"(?<=[\w)\]>]):(?!:)", ": ", text)
    text = re.sub(
        r"\b(pub|fn|struct|enum|trait|type|const|static|impl|mut|dyn|where|unsafe)(?=[\w&*(\[<])",
        r"\1 ",
        text,
    )
    text = re.sub(r"\s*\bwhere\b\s*", " where ", text)
    return re.sub(r"\s+", " ", text).strip(" ;")


@dataclass(frozen=True)
class _Item:
    kind: str  # fn, struct, enum, trait, type, const, static
    name: str
    head: str  # the declaration without its body (normalized)
    start: int
    end: int  # after the body or the `;`
    body: int  # the body's `{`, or -1
    owner: str = ""  # the impl's type, for a method


_ITEM = re.compile(
    r"(?m)^(?P<indent>[ \t]*)(?P<pub>pub\s+)?(?:(?:const|async|unsafe|extern\s+\"C\")\s+)*"
    r"(?P<kind>fn|struct|enum|trait|type|const|static|impl|mod)\b"
)


def _item_end(code: str, i: int, kind: str) -> tuple[int, int]:
    """(end, body start or -1) for an item whose keyword ends at `i`."""
    depth = 0
    j = i
    while j < len(code):
        ch = code[j]
        if ch in "([":
            j = _match(code, j)
            continue
        if ch == "<":
            depth += 1
        elif ch == ">" and j > 0 and code[j - 1] != "-":
            depth -= 1
        elif ch == ";" and depth <= 0:
            return j + 1, -1
        elif ch == "{" and depth <= 0:
            if kind in ("const", "static", "type"):
                j = _match(code, j)
                continue
            return _match(code, j), j
        j += 1
    return len(code), -1


def _items(code: str, start: int = 0, end: int | None = None, owner: str = "") -> list[_Item]:
    out: list[_Item] = []
    stop = len(code) if end is None else end
    i = start
    while True:
        m = _ITEM.search(code, i, stop)
        if m is None:
            break
        if m.group("indent") and not owner:
            i = m.end()  # only top-level items here; impl bodies are read with their owner
            continue
        kind = m.group("kind")
        item_end, body = _item_end(code, m.end(), kind)
        if kind == "impl":
            head = code[m.end() : body if body != -1 else item_end]
            target = re.sub(r"<[^{]*?>", "", head).split(" for ")[-1].strip().split()[0:1]
            # A trait impl's methods cannot be `pub` (E0449), so none are read from one.
            if target and body != -1:
                out += _items(code, body + 1, item_end - 1, owner=target[0].split("<")[0])
            i = item_end
            continue
        if kind == "mod":
            i = item_end
            continue
        name_m = re.match(r"\s*([A-Za-z_]\w*)", code[m.end() :])
        if m.group("pub") and name_m is not None:
            head_end = body if body != -1 else item_end
            head = code[m.start() + len(m.group("indent")) : head_end]
            if kind in ("const", "static"):
                head = head.split("=", 1)[0]
            out.append(
                _Item(kind, name_m.group(1), normalize(head), m.start(), item_end, body, owner)
            )
        i = item_end
    return out


_KINDS: dict[str, SymbolKind] = {
    "fn": "function",
    "struct": "class",
    "enum": "class",
    "trait": "class",
    "type": "class",
    "const": "constant",
    "static": "constant",
}


def extract_rust_signatures(module: str, source: str) -> tuple[PublicSymbol, ...]:
    """Every public item in one Rust file, with its normalized signature."""
    code = strip_comments(source)
    symbols: list[PublicSymbol] = []
    for item in _items(code):
        qual = f"{module}.{item.owner}.{item.name}" if item.owner else f"{module}.{item.name}"
        head = item.head
        if item.kind in ("struct", "enum", "trait") and item.body != -1:
            head = f"{head} {normalize(code[item.body : item.end])}"
        kind: SymbolKind = "method" if item.owner else _KINDS[item.kind]
        line = code.count("\n", 0, item.start) + 1
        symbols.append(PublicSymbol(qual, kind, f"{module}: {head}", line))
    return tuple(symbols)


def rust_decl_blocks(source: str) -> list[tuple[str, str]]:
    """(name, its text) for each top-level public item; methods are `Type.name`."""
    code = strip_comments(source)
    return [
        (f"{i.owner}.{i.name}" if i.owner else i.name, source[i.start : i.end].strip())
        for i in _items(code)
    ]


def rust_use_paths(source: str, crate: str) -> list[str]:
    """Each module path the file uses from the crate: `crate::books::core` -> `books.core`."""
    code = strip_comments(source, strings=True)
    found: list[str] = []
    for m in re.finditer(
        rf"\b(?:crate|{re.escape(crate)})::((?:[a-z_][a-z0-9_]*::)*[a-z_][a-z0-9_]*)", code
    ):
        parts = m.group(1).split("::")
        found.append(".".join(parts))
    return found


def _empty(ret: str) -> str:
    """An empty value of the return type, for the trivial placeholder."""
    r = ret.strip()
    if not r or r == "()":
        return ""
    if r.startswith("Result<"):
        inner = r[len("Result<") : -1].split(",")[0].strip()
        return "Ok(())" if inner == "()" else "Ok(Default::default())"
    if r.startswith("Option<"):
        return "None"
    if r.startswith("&"):
        return 'todo!("ARK placeholder: no empty value of a reference")'
    return "Default::default()"


def rust_placeholder(stub: str, *, trivial: bool = False) -> str:
    """The stub with a body for every function declared without one."""
    code = strip_comments(stub)
    pieces: list[str] = []
    last = 0
    fns = [i for i in _items(code) if i.kind == "fn" and i.body == -1]
    # Methods inside `impl` blocks are found with their owner; free functions too.
    for item in sorted(fns, key=lambda x: x.start):
        semicolon = code.rfind(";", item.start, item.end)
        ret = item.head.split(" -> ", 1)[1] if " -> " in item.head else ""
        ret = ret.split(" where ", 1)[0]
        body = _empty(ret) if trivial else f'todo!("{PLACEHOLDER_MESSAGE}")'
        pieces.append(stub[last:semicolon].rstrip())
        pieces.append(" {\n    " + (body or "") + "\n}" if body else " {}")
        last = semicolon + 1
    pieces.append(stub[last:])
    return "".join(pieces)


__all__ = [
    "PLACEHOLDER_MESSAGE",
    "extract_rust_signatures",
    "normalize",
    "rust_decl_blocks",
    "rust_module_of",
    "rust_placeholder",
    "rust_use_paths",
    "strip_comments",
]
