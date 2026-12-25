"""TypeScript source reading for the ledger, boundaries and placeholders (B4, ADR-028).

Pure text processing on the host, so the plan check and the integrity checks
need no compiler. The type checker (`tsc --noEmit`, strict) runs in the
sandbox; this reader only has to agree with it on what each exported name's
declaration says.

What is read, at the top level of a module:
- `export function f<T>(a: A): R` (with `async`), as `mod.f<T>(a: A): R`;
- `export class C` (its name) and its public members: methods
  `mod.C.m(a: A): R`, the constructor `mod.C.constructor(a: A)`, and fields
  `mod.C.x: T`;
- `export interface I { ... }` and `export type T = ...`, as their text;
- `export const x: T = ...`, as `mod.x: T`;
- `export { a, b as c } from "./m"` and `export { a }`, as re-exports.

Signatures are normalized: comments dropped, whitespace collapsed, and no
space before `,`, `;`, `)`, `>` or `]` or after `(`, `<` and `[`.

Module names are dotted paths under a source root, like Python's:
`src/books/core.ts` is `books.core`, `src/books/index.ts` is `books`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .ledger import PublicSymbol

TS_SUFFIXES = (".ts", ".mts", ".tsx")
_IDENT = r"[A-Za-z_$][A-Za-z0-9_$]*"


def ts_module_of(source_roots: Sequence[str] = ("src",)) -> Callable[[str], str | None]:
    """Dotted module name for a TypeScript source path, or None (tests, other files)."""
    roots = [r.strip("/").replace("\\", "/") for r in source_roots]

    def module_of(path: str) -> str | None:
        norm = path.replace("\\", "/").lstrip("./")
        suffix = next((s for s in TS_SUFFIXES if norm.endswith(s)), None)
        if suffix is None or norm.endswith(".d.ts") or ".test." in norm.rsplit("/", 1)[-1]:
            return None
        for root in roots:
            prefix = f"{root}/" if root else ""
            if prefix and not norm.startswith(prefix):
                continue
            parts = norm[len(prefix) : -len(suffix)].split("/")
            if parts and parts[-1] == "index":
                parts = parts[:-1]
            name = ".".join(p for p in parts if p)
            return name or None
        return None

    return module_of


# ------------------------------------------------------------------ scanning


def strip_comments(source: str, *, strings: bool = False) -> str:
    """The source with comments replaced by spaces; strings and templates kept.

    With `strings`, string and template contents are blanked too (newlines kept),
    so the cheat checks read code only (B9a: `"test.skip("` in a string is text).
    """
    out: list[str] = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = source.find("\n", i)
            j = n if j == -1 else j
            out.append(" ")
            i = j
        elif c == "/" and nxt == "*":
            j = source.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append(" ")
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


def ts_comments(source: str) -> list[tuple[int, str]]:
    """(line, text) of each comment; text inside strings and templates is not a comment."""
    out: list[tuple[int, str]] = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if c == "/" and nxt in "/*":
            end = source.find("\n", i) if nxt == "/" else source.find("*/", i + 2)
            end = n if end == -1 else (end if nxt == "/" else end + 2)
            out.append((source.count("\n", 0, i) + 1, source[i:end]))
            i = end
        elif c in "\"'`":
            i = _string_end(source, i)
        else:
            i += 1
    return out


def _string_end(source: str, start: int) -> int:
    quote = source[start]
    i = start + 1
    n = len(source)
    depth = 0
    while i < n:
        c = source[i]
        if c == "\\":
            i += 2
            continue
        if quote == "`" and c == "$" and i + 1 < n and source[i + 1] == "{":
            depth += 1
            i += 2
            continue
        if quote == "`" and c == "}" and depth:
            depth -= 1
        elif c == quote and not depth:
            return i + 1
        i += 1
    return n


_OPEN = {"(": ")", "[": "]", "{": "}", "<": ">"}


def _match(source: str, start: int) -> int:
    """Index just past the bracket that closes the one at `start` (strings skipped)."""
    stack = [_OPEN[source[start]]]
    i = start + 1
    n = len(source)
    while i < n and stack:
        c = source[i]
        if c in "\"'`":
            i = _string_end(source, i)
            continue
        if c == "=" and i + 1 < n and source[i + 1] == ">":
            i += 2  # an arrow is not a closing angle bracket
            continue
        if c in _OPEN and not (c == "<" and stack[-1] != ">" and not _generic_start(source, i)):
            stack.append(_OPEN[c])
        elif c == stack[-1]:
            stack.pop()
        i += 1
    return i


def _generic_start(source: str, i: int) -> bool:
    """`<` opens type arguments when it follows a name, not a comparison's operand."""
    before = source[:i].rstrip()
    return bool(before) and (before[-1].isalnum() or before[-1] in "_$")


def _member_separators(text: str) -> str:
    """Inside `{}`, `;` and `,` both separate members: use `;`, and drop a trailing one."""
    out: list[str] = []
    depth = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c in "\"'`":
            j = _string_end(text, i)
            out.append(text[i:j])
            i = j
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            while out and out[-1] in " ;,":
                out.pop()
            if out and out[-1] != "{":
                out.append(" ")
        elif c == "," and depth > 0 and _inside_braces_directly(out):
            c = ";"
        out.append(c)
        i += 1
    return "".join(out)


def _inside_braces_directly(before: list[str]) -> bool:
    """True when the innermost open bracket before here is `{` (not `(`, `[` or `<`)."""
    depth = 0
    for c in reversed(before):
        if c in ")]>}":
            depth += 1
        elif c in "([<{":
            if depth == 0:
                return c == "{"
            depth -= 1
    return False


def normalize(text: str) -> str:
    text = _member_separators(" ".join(text.split()))
    text = " ".join(text.split())
    # A leading `|` or `&` (`type T = | A | B`) is layout, not meaning (B4b trial).
    text = re.sub(r"([=:(<\[,])\s*[|&](?![|&])\s*", r"\1 ", text)
    text = re.sub(r"\s+([,;)\]>])", r"\1", text)
    # A trailing comma in a list (`(a, b,)`, `[A, B,]`, `<T,>`) is layout too (B5a trial).
    text = re.sub(r",([)\]>])", r"\1", text)
    text = re.sub(r"([(\[<])\s+", r"\1", text)
    text = re.sub(r"\s*:\s*", ": ", text)
    return text.rstrip(" ;")


@dataclass(frozen=True)
class _Decl:
    kind: str
    name: str
    head: str  # the declaration up to its body, normalized
    body: str  # the text inside `{}` for classes and interfaces, or ""
    end: int


def _skip_ws(source: str, i: int) -> int:
    while i < len(source) and source[i].isspace():
        i += 1
    return i


def _top_level_exports(source: str) -> list[_Decl]:
    """Each top-level `export ...` declaration (comments already stripped)."""
    return _exports_with_starts(source)[0]


def _exports_with_starts(source: str) -> tuple[list[_Decl], list[int]]:
    decls: list[_Decl] = []
    starts: list[int] = []
    i, n, depth = 0, len(source), 0
    while i < n:
        c = source[i]
        if c in "\"'`":
            i = _string_end(source, i)
            continue
        if c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
        elif depth == 0 and source.startswith("export", i) and _word_at(source, i, "export"):
            decl = _read_export(source, i + len("export"))
            if decl is not None:
                decls.append(decl)
                starts.append(i)
                i = decl.end
                continue
        i += 1
    return decls, starts


def _word_at(source: str, i: int, word: str) -> bool:
    before = source[i - 1] if i else " "
    after = source[i + len(word)] if i + len(word) < len(source) else " "
    return not (before.isalnum() or before in "_$") and not (after.isalnum() or after in "_$")


def _read_export(source: str, i: int) -> _Decl | None:
    i = _skip_ws(source, i)
    rest = source[i:]
    m = re.match(rf"(default\s+)?(declare\s+)?(async\s+)?function\s*\*?\s*({_IDENT})", rest)
    if m:
        name = m.group(4)
        j = i + m.end()
        j = _skip_ws(source, j)
        if j < len(source) and source[j] == "<":
            j = _match(source, j)
        j = _skip_ws(source, j)
        if j >= len(source) or source[j] != "(":
            return None
        j = _match(source, j)
        k = _return_type_end(source, j)
        head = source[i + m.start(4) : k]
        prefix = "async " if m.group(3) else ""
        end = _match(source, k) if k < len(source) and source[k] == "{" else k + 1
        return _Decl("function", name, prefix + normalize(head), "", end)
    m = re.match(rf"(abstract\s+)?class\s+({_IDENT})", rest)
    if m:
        name = m.group(2)
        j = source.find("{", i + m.end())
        if j == -1:
            return None
        end = _match(source, j)
        return _Decl("class", name, normalize(source[i:j]), source[j + 1 : end - 1], end)
    m = re.match(rf"interface\s+({_IDENT})", rest)
    if m:
        j = source.find("{", i + m.end())
        if j == -1:
            return None
        end = _match(source, j)
        return _Decl("interface", m.group(1), normalize(source[i:end]), "", end)
    m = re.match(rf"type\s+({_IDENT})", rest)
    if m:
        end = _statement_end(source, i + m.end())
        return _Decl("type", m.group(1), normalize(source[i:end]), "", end + 1)
    m = re.match(rf"(const|let)\s+({_IDENT})\s*:", rest)
    if m:
        start = i + m.end()
        end = _type_end(source, start)
        head = f"{m.group(2)}: {normalize(source[start:end])}"
        return _Decl("const", m.group(2), head, "", _statement_end(source, end) + 1)
    m = re.match(r"\{", rest)
    if m:
        end = _match(source, i)
        names = source[i + 1 : end - 1]
        tail = re.match(r"\s*from\s*(['\"])([^'\"]+)\1", source[end:])
        origin = tail.group(2) if tail else ""
        stop = end + (tail.end() if tail else 0)
        return _Decl("reexport", origin, normalize(names), "", stop)
    return None


def _return_type_end(source: str, j: int) -> int:
    """After the parameters: past an optional `: Type`, at `{`, `;` or a line end."""
    k = _skip_ws(source, j)
    if k < len(source) and source[k] == ":":
        return _type_end(source, k + 1)
    return k


def _type_end(source: str, start: int) -> int:
    """Where a type annotation ends: at a top-level `{` body, `;`, `=` or newline."""
    i = start
    n = len(source)
    while i < n:
        c = source[i]
        if c in "\"'`":
            i = _string_end(source, i)
            continue
        if c in "([<" or (c == "{" and not source[start:i].strip()):
            i = _match(source, i)
            continue
        if c == "{" and source[start:i].rstrip().endswith(("|", "&", "<", ",", ":", "=>")):
            i = _match(source, i)
            continue
        if c == "=" and i + 1 < n and source[i + 1] == ">":
            i += 2
            continue
        if c in "{;=,)" or c == "\n":
            if c == "\n" and source[start:i].rstrip().endswith(("|", "&", "=>", ":")):
                i += 1
                continue
            return i
        i += 1
    return n


def _statement_end(source: str, start: int) -> int:
    i, n = start, len(source)
    while i < n:
        c = source[i]
        if c in "\"'`":
            i = _string_end(source, i)
            continue
        if c in "([{<":
            i = _match(source, i) if c != "<" or _generic_start(source, i) else i + 1
            continue
        if c == ";":
            return i
        if c == "\n" and not source[start:i].rstrip().endswith(("=", "|", "&", ",", "=>")):
            nxt = source[i:].lstrip()
            if not nxt.startswith(("|", "&", "=>", ".")):
                return i
        i += 1
    return n


_MEMBER = re.compile(
    rf"^(?:(public|private|protected)\s+)?(static\s+)?(readonly\s+)?(async\s+)?"
    rf"(get\s+|set\s+)?(#?{_IDENT}|constructor)\s*(\?)?"
)


def _class_members(body: str) -> list[tuple[str, str, str]]:
    """(kind, name, signature text) for each public member of a class body."""
    members: list[tuple[str, str, str]] = []
    i, n = 0, len(body)
    while i < n:
        i = _skip_ws(body, i)
        if i >= n:
            break
        if body[i] in ";,":
            i += 1
            continue
        m = _MEMBER.match(body[i:])
        if m is None or not m.group(6):
            i = _statement_end(body, i) + 1
            continue
        name = m.group(6)
        hidden = m.group(1) in ("private", "protected") or name.startswith("#")
        j = i + m.end()
        j = _skip_ws(body, j)
        if j < n and body[j] == "<":
            j = _match(body, j)
            j = _skip_ws(body, j)
        if j < n and body[j] == "(":
            p_end = _match(body, j)
            k = _return_type_end(body, p_end)
            sig_start = i + m.start(6)
            head = normalize(body[sig_start:k])
            if m.group(4):
                head = "async " + head
            k = _skip_ws(body, k)
            end = _match(body, k) if k < n and body[k] == "{" else _statement_end(body, k) + 1
            if not hidden and not m.group(5):
                kind = "method"
                members.append((kind, name, ("static " if m.group(2) else "") + head))
            if name == "constructor":
                members.extend(_parameter_properties(body[j + 1 : p_end - 1]))
            i = end
            continue
        # A field: `name?: Type = value;`
        k = _skip_ws(body, j)
        type_text = ""
        if k < n and body[k] == ":":
            t_end = _type_end(body, k + 1)
            type_text = normalize(body[k + 1 : t_end])
            k = t_end
        end = _statement_end(body, k) + 1
        if not hidden:
            mark = "?" if m.group(7) else ""
            ro = "readonly " if m.group(3) else ""
            st = "static " if m.group(2) else ""
            members.append(("property", name, f"{st}{ro}{name}{mark}: {type_text}"))
        i = end
    return members


def _parameter_properties(params: str) -> list[tuple[str, str, str]]:
    """`constructor(public readonly x: T)` declares field `x`."""
    out: list[tuple[str, str, str]] = []
    for part in _split_top(params, ","):
        m = re.match(rf"\s*(public|readonly)\s+(readonly\s+)?({_IDENT})\s*(\?)?\s*:\s*(.+)", part)
        if m:
            ro = "readonly " if (m.group(1) == "readonly" or m.group(2)) else ""
            kind_text = normalize(m.group(5).split("=")[0])
            out.append(("property", m.group(3), f"{ro}{m.group(3)}{m.group(4) or ''}: {kind_text}"))
    return out


def _split_top(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c in "\"'`":
            j = _string_end(text, i)
            current.append(text[i:j])
            i = j
            continue
        if c in "([{<":
            depth += 1
        elif c in ")]}>":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(c)
        i += 1
    if "".join(current).strip():
        parts.append("".join(current))
    return parts


# ------------------------------------------------------------------ the ledger


def extract_ts_signatures(module: str, source: str) -> tuple[PublicSymbol, ...]:
    """Sorted exported symbols of one TypeScript module (re-exports excluded)."""
    text = strip_comments(source)
    symbols: list[PublicSymbol] = []
    for decl in _top_level_exports(text):
        qual = f"{module}.{decl.name}" if module else decl.name
        line = text.count("\n", 0, decl.end) + 1
        if decl.kind == "function":
            symbols.append(PublicSymbol(qual, "function", f"{module}.{decl.head}", line))
        elif decl.kind == "class":
            symbols.append(PublicSymbol(qual, "class", qual, line))
            for kind, name, sig in _class_members(decl.body):
                symbols.append(
                    PublicSymbol(
                        f"{qual}.{name}",
                        "method" if kind == "method" else "property",
                        f"{qual}.{sig}",
                        line,
                    )
                )
        elif decl.kind in ("interface", "type"):
            symbols.append(PublicSymbol(qual, "class", f"{module}: {decl.head}", line))
        elif decl.kind == "const":
            symbols.append(PublicSymbol(qual, "constant", f"{module}.{decl.head}", line))
    return tuple(sorted(symbols, key=lambda s: s.qualname))


def ts_export_blocks(source: str) -> list[tuple[str, str]]:
    """(name, text) of each top-level export, comments dropped, re-exports excluded."""
    text = strip_comments(source)
    decls, starts = _exports_with_starts(text)
    return [
        (d.name, text[s : d.end].strip())
        for d, s in zip(decls, starts, strict=True)
        if d.kind != "reexport"
    ]


def ts_reexports(source: str) -> list[tuple[str, str, str]]:
    """(origin specifier, exported name, original name) for each `export { ... }`."""
    out: list[tuple[str, str, str]] = []
    for decl in _top_level_exports(strip_comments(source)):
        if decl.kind != "reexport":
            continue
        for item in decl.head.split(","):
            item = item.strip().removeprefix("type ").strip()
            if not item:
                continue
            m = re.match(rf"({_IDENT})(?:\s+as\s+({_IDENT}))?$", item)
            if m:
                out.append((decl.name, m.group(2) or m.group(1), m.group(1)))
    return out


def resolve_ts_module(origin: str, importer: str) -> str | None:
    """The dotted module a relative specifier names, from module `importer`'s file.

    `importer` is the module's dotted name and whether it is an index file is
    not known here, so `./x` is resolved against the importer's package (its
    name without the last part). Non-relative specifiers are packages: None.
    """
    if not origin.startswith("."):
        return None
    base = importer.split(".")[:-1] if importer else []
    for part in origin.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not base:
                return None
            base = base[:-1]
        else:
            base.append(re.sub(r"\.(m?ts|tsx|js|mjs)$", "", part))
    if base and base[-1] == "index":
        base = base[:-1]
    return ".".join(base)


def resolve_ts_reexports(
    sources: Mapping[str, tuple[str, bool]], signatures: Mapping[str, str]
) -> dict[str, str]:
    """Signatures for names a module re-exports, mapped onto that module."""
    out: dict[str, str] = {}
    for module, (source, is_index) in sources.items():
        importer = f"{module}.index" if is_index else module
        for origin, exported, original in ts_reexports(source):
            target_module = resolve_ts_module(origin, importer) if origin else module
            if target_module is None:
                continue
            source_name = f"{target_module}.{original}"
            target = f"{module}.{exported}"
            for qual, sig in signatures.items():
                if qual == source_name or qual.startswith(source_name + "."):
                    new_qual = target + qual[len(source_name) :]
                    if new_qual in signatures:
                        continue
                    if sig.startswith(qual):
                        out[new_qual] = new_qual + sig[len(qual) :]
                    elif sig.startswith(f"{target_module}: "):
                        out[new_qual] = f"{module}: " + sig[len(target_module) + 2 :]
    return out


# ------------------------------------------------------------------ imports


_IMPORT_RE = re.compile(
    r"""(?:^|[;\s])(?:import|export)\s+(?:type\s+)?(?:[^'";]*?\s+from\s+)?(['"])([^'"]+)\1"""
    r"""|\bimport\s*\(\s*(['"])([^'"]+)\3\s*\)"""
    r"""|\brequire\s*\(\s*(['"])([^'"]+)\5\s*\)""",
    re.S,
)


def ts_import_specifiers(source: str) -> list[str]:
    """Every module specifier a file imports, re-exports, `import()`s or `require()`s."""
    text = strip_comments(source)
    return [m.group(2) or m.group(4) or m.group(6) for m in _IMPORT_RE.finditer(text)]


# ------------------------------------------------------------------ placeholders


PLACEHOLDER_MESSAGE = "ARK placeholder: not built yet"


def _empty_value(return_type: str) -> str | None:
    """A trivial value of a return type, or None if ARK cannot make one."""
    t = return_type.strip()
    if t.startswith("Promise<") and t.endswith(">"):
        inner = _empty_value(t[len("Promise<") : -1])
        return None if inner is None else f"Promise.resolve({inner or 'undefined'})"
    if t in ("void", "undefined", "never", ""):
        return ""
    if t == "number":
        return "0"
    if t == "bigint":
        return "0n"
    if t == "string":
        return '""'
    if t == "boolean":
        return "false"
    if t == "null" or t.endswith("| null"):
        return "null"
    if t.endswith("| undefined") or t.endswith("?"):
        return "undefined"
    if t.endswith("[]") or t.startswith(("Array<", "ReadonlyArray<", "readonly ")):
        return "[]"
    if t.startswith(("Record<", "{")):
        return "{}"
    if t.startswith("Map<"):
        return "new Map()"
    if t.startswith("Set<"):
        return "new Set()"
    return None


def ts_placeholder(stub: str, *, trivial: bool = False) -> str:
    """Stub declarations turned into code: bodies throw, or return empty values.

    A bodiless function or method (ending in `;`) gets a body. With `trivial`,
    the body returns an empty value of its return type where ARK can make one
    (the test session must still fail on it), else it throws.
    """
    text = strip_comments(stub)
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        m = re.compile(
            rf"(export\s+)?(async\s+)?function\s+{_IDENT}\s*(<)?|"
            rf"^(\s*)(?:(?:public|static|readonly|async)\s+)*({_IDENT}|constructor)\s*(<)?(?=\s*\()",
            re.M,
        ).search(text, i)
        if m is None:
            out.append(text[i:])
            break
        j = m.end()
        if m.group(3) or m.group(6):
            j = _match(text, j - 1)
        j = _skip_ws(text, j)
        if j >= n or text[j] != "(":
            out.append(text[i : m.end()])
            i = m.end()
            continue
        p_end = _match(text, j)
        k = _return_type_end(text, p_end)
        after = _skip_ws(text, k)
        if after < n and text[after] == ";":
            ret = ""
            colon = _skip_ws(text, p_end)
            if colon < n and text[colon] == ":":
                ret = normalize(text[colon + 1 : k])
            is_async = bool(m.group(2)) or "async " in m.group(0)
            name = m.group(5) or ""
            body = _body(ret, trivial=trivial, is_async=is_async, constructor=name == "constructor")
            out.append(text[i:k] + " " + body)
            i = after + 1
        else:
            out.append(text[i : m.end()])
            i = m.end()
    return "".join(out)


def _body(ret: str, *, trivial: bool, is_async: bool, constructor: bool) -> str:
    throw = f'{{ throw new Error("{PLACEHOLDER_MESSAGE}"); }}'
    if constructor or not trivial:
        return throw
    target = ret[len("Promise<") : -1] if is_async and ret.startswith("Promise<") else ret
    value = _empty_value(target)
    if value is None:
        return throw
    return f"{{ return {value}; }}" if value else "{ return; }"


__all__ = [
    "PLACEHOLDER_MESSAGE",
    "TS_SUFFIXES",
    "extract_ts_signatures",
    "normalize",
    "resolve_ts_module",
    "resolve_ts_reexports",
    "strip_comments",
    "ts_comments",
    "ts_export_blocks",
    "ts_import_specifiers",
    "ts_module_of",
    "ts_placeholder",
    "ts_reexports",
]
