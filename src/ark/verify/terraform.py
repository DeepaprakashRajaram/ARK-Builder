"""Terraform (HCL) source readers for the OpenTofu pack (B9d), no parser dependency.

- **Modules:** every folder under `src/` that holds `.tf` files is a module:
  `src/network/main.tf` is `network`. Files directly in `src/` and the root are
  not design modules (the root holds only ARK's `versions.tf`).
- **Public names:** a module's variables and outputs, as `network.var.cidr` and
  `network.output.vpc_id`. A variable's signature is its type, and whether it is
  optional (has a default); an output's is its name, and whether it is
  sensitive. Layout never changes a signature.
- **Module sources:** `module` blocks' `source`, resolved to a module when local.
- **Placeholders:** the stub's variables, and each output failing with a
  precondition ("ARK placeholder: not built yet"), or `""` for the empty
  values check.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .ledger import PublicSymbol

PLACEHOLDER_MESSAGE = "ARK placeholder: not built yet"


def tofu_module_of(source_roots: Sequence[str] = ("src",)) -> Callable[[str], str | None]:
    """`src/network/main.tf` -> `network`; None for files outside a module folder."""
    roots = [r.strip("/") for r in source_roots]

    def module_of(path: str) -> str | None:
        if not path.endswith(".tf"):
            return None
        for root in roots:
            if path.startswith(root + "/"):
                parts = path[len(root) + 1 :].split("/")[:-1]
                if parts and all(re.fullmatch(r"[a-z][a-z0-9_]*", p) for p in parts):
                    return ".".join(parts)
        return None

    return module_of


def _heredoc_end(source: str, start: int) -> int:
    """The index after a heredoc that starts at `start` (`<<EOF` or `<<-EOF`), else -1."""
    m = re.compile(r"<<-?([A-Za-z_][A-Za-z0-9_]*)[ \t]*\n").match(source, start)
    if m is None:
        return -1
    end = re.compile(rf"(?m)^[ \t]*{re.escape(m.group(1))}[ \t]*$").search(source, m.end())
    return len(source) if end is None else end.end()


def _string_end(source: str, start: int) -> int:
    """The index after the quoted string at `start`, with `${...}` holding nested strings."""
    i = start + 1
    while i < len(source):
        c = source[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        if c == "\n":
            return i  # an unclosed string ends at the line, as HCL reports it
        if source.startswith(("${", "%{"), i):
            depth = 1
            i += 2
            while i < len(source) and depth:
                if source[i] == '"':
                    i = _string_end(source, i)
                    continue
                depth += {"{": 1, "}": -1}.get(source[i], 0)
                i += 1
            continue
        i += 1
    return len(source)


def strip_comments(source: str, *, strings: bool = False) -> str:
    """The source with comments blanked (`#`, `//`, `/* */`); lines and offsets kept.

    With `strings`, quoted text and heredocs are blanked too (the quotes stay), so a
    pattern that only appears inside text is never read as code.
    """
    out = list(source)

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    i = 0
    while i < len(source):
        c = source[i]
        if c == '"':
            end = _string_end(source, i)
            if strings:
                blank(i + 1, max(i + 1, end - 1))
            i = end
        elif source.startswith("<<", i) and (end := _heredoc_end(source, i)) != -1:
            if strings:
                blank(source.index("\n", i) + 1, end)
            i = end
        elif c == "#" or source.startswith("//", i):
            end = source.find("\n", i)
            end = len(source) if end == -1 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = len(source) if end == -1 else end + 2
            blank(i, end)
            i = end
        else:
            i += 1
    return "".join(out)


@dataclass(frozen=True)
class Block:
    kind: str  # `variable`, `output`, `resource`, `module`, `run`, ...
    labels: tuple[str, ...]
    body: str  # the text between the braces, comments blanked
    start: int  # offset of the block's first character
    end: int  # offset after its closing brace
    line: int


_HEADER = re.compile(r'(?m)^[ \t]*([a-z_][a-z0-9_]*)((?:[ \t]+"[^"\n]*")*)[ \t]*\{')


def _close(code: str, open_at: int) -> int:
    """The index after the `}` matching the `{` at `open_at`, skipping strings and heredocs."""
    depth = 0
    i = open_at
    while i < len(code):
        c = code[i]
        if c == '"':
            i = _string_end(code, i)
            continue
        if code.startswith("<<", i) and (end := _heredoc_end(code, i)) != -1:
            i = end
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(code)


def blocks(source: str) -> list[Block]:
    """The top-level blocks of an HCL file, in order."""
    code = strip_comments(source)
    found: list[Block] = []
    i = 0
    while (m := _HEADER.search(code, i)) is not None:
        brace = m.end() - 1
        end = _close(code, brace)
        labels = tuple(re.findall(r'"([^"\n]*)"', m.group(2)))
        found.append(
            Block(
                m.group(1),
                labels,
                code[brace + 1 : end - 1],
                m.start(),
                end,
                code.count("\n", 0, m.start()) + 1,
            )
        )
        i = end
    return found


def attribute(body: str, name: str) -> str | None:
    """A block's own attribute expression (`type = list(string)`), not a nested block's."""
    depth = 0
    i = 0
    line_start = True
    while i < len(body):
        c = body[i]
        if c == '"':
            i = _string_end(body, i)
            line_start = False
            continue
        if line_start and depth == 0:
            m = re.compile(rf"[ \t]*{re.escape(name)}[ \t]*=(?!=)").match(body, i)
            if m is not None:
                return _expression(body, m.end()).strip()
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
        line_start = c == "\n"
        i += 1
    return None


def _expression(body: str, start: int) -> str:
    """The expression from `start` to its line's end, or on while brackets stay open."""
    depth = 0
    i = start
    while i < len(body):
        c = body[i]
        if c == '"':
            i = _string_end(body, i)
            continue
        if body.startswith("<<", i) and (end := _heredoc_end(body, i)) != -1:
            i = end
            continue
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
        elif c == "\n" and depth <= 0:
            return body[start:i]
        i += 1
    return body[start:]


def normalize(text: str) -> str:
    """One canonical form for an expression, whatever its layout (newlines, commas)."""
    s = re.sub(r"\s*\n\s*", ",", text.strip())
    s = re.sub(r"\s*,[\s,]*", ", ", s)
    s = re.sub(r"([\[({]), ", r"\1", s)
    s = re.sub(r", ([\])}])", r"\1", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"([\[({]) ", r"\1", s)
    s = re.sub(r" ([\])}])", r"\1", s)
    s = re.sub(r"\s*=\s*", " = ", s)
    return s.strip(", ")


def _variable_signature(module: str, block: Block) -> str:
    kind = normalize(attribute(block.body, "type") or "any")
    optional = " (optional)" if attribute(block.body, "default") is not None else ""
    return f"{module}: variable {block.labels[0]}: {kind}{optional}"


def _output_signature(module: str, block: Block) -> str:
    sensitive = (attribute(block.body, "sensitive") or "").strip() == "true"
    return f"{module}: output {block.labels[0]}" + (" (sensitive)" if sensitive else "")


def extract_tofu_signatures(module: str, source: str) -> tuple[PublicSymbol, ...]:
    """The module's variables and outputs in this file, as public symbols."""
    found: list[PublicSymbol] = []
    for b in blocks(source):
        if len(b.labels) != 1:
            continue
        if b.kind == "variable":
            found.append(
                PublicSymbol(
                    f"{module}.var.{b.labels[0]}",
                    "constant",
                    _variable_signature(module, b),
                    b.line,
                )
            )
        elif b.kind == "output":
            found.append(
                PublicSymbol(
                    f"{module}.output.{b.labels[0]}",
                    "property",
                    _output_signature(module, b),
                    b.line,
                )
            )
    return tuple(found)


def tofu_decl_blocks(source: str) -> list[tuple[str, str]]:
    """(`var.cidr` / `output.vpc_id`, the block's text) for each variable and output."""
    short = {"variable": "var", "output": "output"}
    return [
        (f"{short[b.kind]}.{b.labels[0]}", source[b.start : b.end].strip())
        for b in blocks(source)
        if b.kind in short and len(b.labels) == 1
    ]


def module_sources(source: str) -> list[tuple[str, int]]:
    """Each `module` block's `source` text (unquoted) and line."""
    out: list[tuple[str, int]] = []
    for b in blocks(source):
        if b.kind != "module":
            continue
        raw = attribute(b.body, "source") or ""
        m = re.fullmatch(r'\s*"([^"]*)"\s*', raw)
        out.append((m.group(1) if m else raw.strip(), b.line))
    return out


def resolve_source(path: str, source: str, source_roots: Sequence[str] = ("src",)) -> str | None:
    """The module a local `source` names from the file at `path`; None if not local or outside."""
    if not source.startswith(("./", "../")):
        return None
    folder = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
    return tofu_module_of(source_roots)(folder + "/main.tf")


def _placeholder_variable(block: Block) -> str:
    """A variable with only its interface: no `validation`, which the task builds."""
    lines = [f'variable "{block.labels[0]}" {{']
    for name in ("type", "description", "default", "sensitive", "nullable"):
        value = attribute(block.body, name)
        if value is not None:
            lines.append(f"  {name} = {value}")
    return "\n".join([*lines, "}"])


def _placeholder_output(block: Block, *, trivial: bool) -> str:
    lines = [f'output "{block.labels[0]}" {{']
    description = attribute(block.body, "description")
    if description is not None:
        lines.append(f"  description = {description}")
    sensitive = attribute(block.body, "sensitive")
    if sensitive is not None:
        lines.append(f"  sensitive   = {sensitive}")  # part of the output's signature
    # The empty values check uses "": OpenTofu drops a null output from state, and
    # 1.13 crashes when a test asserts on one.
    lines.append('  value       = ""' if trivial else "  value       = null")
    if not trivial:
        lines += [
            "",
            "  precondition {",
            # A condition must refer to something; the workspace is never this name.
            '    condition     = terraform.workspace == "ark-placeholder"',
            f'    error_message = "{PLACEHOLDER_MESSAGE}"',
            "  }",
        ]
    return "\n".join([*lines, "}"])


def tofu_placeholder(stub: str, *, trivial: bool = False) -> str:
    """The stub's variables, and each output failing (or `""` with `trivial`).

    A variable keeps only its interface (type, description, default): a
    `validation` rule is behaviour the task builds, so a test that expects bad
    input to be refused fails first. A `terraform` block (its providers) is
    kept; resources, locals and the rest are not.
    """
    parts: list[str] = []
    for b in blocks(stub):
        if b.kind == "output" and len(b.labels) == 1:
            parts.append(_placeholder_output(b, trivial=trivial))
        elif b.kind == "variable" and len(b.labels) == 1:
            parts.append(_placeholder_variable(b))
        elif b.kind == "terraform":
            parts.append(stub[b.start : b.end].strip())
    return "\n\n".join(parts) + "\n"


__all__ = [
    "PLACEHOLDER_MESSAGE",
    "Block",
    "attribute",
    "blocks",
    "extract_tofu_signatures",
    "module_sources",
    "normalize",
    "resolve_source",
    "strip_comments",
    "tofu_decl_blocks",
    "tofu_module_of",
    "tofu_placeholder",
]
