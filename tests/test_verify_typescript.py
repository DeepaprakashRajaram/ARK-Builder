"""B4: reading TypeScript for the ledger, boundaries and placeholders, without a compiler."""

from __future__ import annotations

from ark.verify.typescript import (
    extract_ts_signatures,
    resolve_ts_module,
    resolve_ts_reexports,
    ts_import_specifiers,
    ts_module_of,
    ts_placeholder,
)


def sigs(source: str, module: str = "books.core") -> dict[str, str]:
    return {s.qualname: s.signature for s in extract_ts_signatures(module, source)}


def test_module_names_are_dotted_paths_under_the_source_root() -> None:
    of = ts_module_of(("src",))
    assert of("src/books/core.ts") == "books.core"
    assert of("src/books/index.ts") == "books"
    assert of("src/books/core.test.ts") is None
    assert of("src/books/types.d.ts") is None
    assert of("tests/acceptance/t1.test.ts") is None
    assert of("src/books/core.py") is None


def test_exported_functions_with_generics_defaults_and_object_types() -> None:
    source = """
    // a comment with { braces } and export function fake(): void
    export function add(title: string, author: string): void {
      const s = "} not a brace {";
      if (title.length > 0) { list.push({ title, author }); }
    }
    export async function load(path: string): Promise<Book[]> { return []; }
    export function pick<T extends { id: number }>(items: T[], id = 3): T | undefined {
      return items.find((x) => x.id === id);
    }
    export function apply(f: (a: number, b: number) => number,
        opts: { strict?: boolean } = {}): number {
      return f(1, 2);
    }
    function hidden(): void {}
    """
    found = sigs(source)
    assert found == {
        "books.core.add": "books.core.add(title: string, author: string): void",
        "books.core.load": "books.core.async load(path: string): Promise<Book[]>",
        "books.core.pick": (
            "books.core.pick<T extends { id: number }>(items: T[], id = 3): T | undefined"
        ),
        "books.core.apply": (
            "books.core.apply(f: (a: number, b: number) => number, "
            "opts: { strict?: boolean } = {}): number"
        ),
    }


def test_a_stub_and_its_implementation_give_the_same_signature() -> None:
    stub = "export function add(title: string,\n  author: string): void;\n"
    code = "export function add(title: string, author: string): void {\n  books.push(title);\n}\n"
    assert sigs(stub) == sigs(code)


def test_class_members_are_public_methods_fields_and_parameter_properties() -> None:
    source = """
    export class Store {
      readonly path: string;
      private cache = new Map<string, string>();
      #secret = 1;
      static version: number = 2;
      constructor(path: string, public readonly limit: number = 10) { this.path = path; }
      get(key: string): string | undefined { return this.cache.get(key); }
      async save(): Promise<void> { await write(this.path); }
      protected flush(): void {}
      get size(): number { return this.cache.size; }
    }
    """
    found = sigs(source, "kv.store")
    assert found == {
        "kv.store.Store": "kv.store.Store",
        "kv.store.Store.path": "kv.store.Store.readonly path: string",
        "kv.store.Store.version": "kv.store.Store.static version: number",
        "kv.store.Store.constructor": (
            "kv.store.Store.constructor(path: string, public readonly limit: number = 10)"
        ),
        "kv.store.Store.limit": "kv.store.Store.readonly limit: number",
        "kv.store.Store.get": "kv.store.Store.get(key: string): string | undefined",
        "kv.store.Store.save": "kv.store.Store.async save(): Promise<void>",
    }


def test_interfaces_types_and_constants() -> None:
    source = """
    export interface Book {
      title: string;
      author: string; // who wrote it
    }
    export type Sort = "title" | "author";
    export const LIMIT: number = 100;
    const local = 1;
    """
    found = sigs(source)
    assert (
        found["books.core.Book"] == "books.core: interface Book { title: string; author: string }"
    )
    assert found["books.core.Sort"] == 'books.core: type Sort = "title" | "author"'
    assert found["books.core.LIMIT"] == "books.core.LIMIT: number"
    assert "books.core.local" not in found


def test_reexports_from_an_index_count_as_provided_there() -> None:
    core = "export function add(a: number): number { return a; }\nexport class Store {}\n"
    index = 'export { add, Store as KV } from "./core.ts";\n'
    signatures = {s.qualname: s.signature for s in extract_ts_signatures("books.core", core)}
    out = resolve_ts_reexports({"books.core": (core, False), "books": (index, True)}, signatures)
    assert out["books.add"] == "books.add(a: number): number"
    assert out["books.KV"] == "books.KV"
    assert resolve_ts_module("../util/x.ts", "books.cli") == "util.x"
    assert resolve_ts_module("node:fs", "books.cli") is None


def test_import_specifiers_cover_every_form() -> None:
    source = """
    import { add } from "./core.ts";
    import type { Book } from '../types.ts';
    import * as fs from "node:fs";
    import "./side-effect.ts";
    export { x } from "./x.ts";
    const m = await import("./lazy.ts");
    const old = require("left-pad");
    // import { fake } from "./commented.ts";
    const s = "import { y } from './in-a-string.ts'";
    """
    found = ts_import_specifiers(source)
    assert found[:6] == [
        "./core.ts",
        "../types.ts",
        "node:fs",
        "./side-effect.ts",
        "./x.ts",
        "./lazy.ts",
    ]
    assert "left-pad" in found and "./commented.ts" not in found


def test_placeholders_throw_and_the_trivial_variant_returns_empty_values() -> None:
    stub = (
        "export function add(a: number, b: number): number;\n"
        "export function names(): string[];\n"
        "export async function load(p: string): Promise<boolean>;\n"
        "export class Store {\n"
        "  constructor(path: string);\n"
        "  get(key: string): string | undefined;\n"
        "  close(): void;\n"
        "}\n"
    )
    throwing = ts_placeholder(stub)
    assert throwing.count("throw new Error") == 6
    assert "export function add(a: number, b: number): number {" in throwing
    trivial = ts_placeholder(stub, trivial=True)
    assert "{ return 0; }" in trivial and "{ return []; }" in trivial
    assert "{ return false; }" in trivial and "{ return undefined; }" in trivial
    assert "{ return; }" in trivial
    assert "constructor(path: string) { throw new Error" in trivial
    # The placeholder declares the same names and signatures as the stub.
    assert sigs(throwing) == sigs(stub)


def test_the_typescript_pack_loads_with_its_formats_and_tools() -> None:
    from pathlib import Path

    from ark.domain.plan import acceptance_test_file
    from ark.verify.pack import load_pack

    pack = load_pack(Path(__file__).resolve().parents[1] / "packs" / "typescript")
    assert pack.language == "typescript" and pack.node_tests
    assert (pack.lint_result_format, pack.type_check_result_format) == ("biome_json", "tsc_text")
    assert pack.npm_tools_lock is not None and pack.npm_tools_guest_dir == "/tmp/ark-ts"  # noqa: S108
    assert acceptance_test_file("T3", "typescript") == "tests/acceptance/t3.test.ts"
    assert acceptance_test_file("T3") == "tests/acceptance/test_t3.py"


def test_typescript_stubs_declare_and_never_implement() -> None:
    from ark.app.plan import typescript_stub_reader

    read = typescript_stub_reader(("src",))
    names, why = read("src/books/core.ts", "export function add(a: number): number;\n")
    assert why == "" and [p.signature for p in names] == ["books.core.add(a: number): number"]
    _, why = read("src/books/core.ts", "export function add(a: number): number { return a; }\n")
    assert "has code" in why
    _, why = read("src/books/core.py", "def add() -> None: ...\n")
    assert "not a TypeScript source file" in why
    _, why = read("src/books/core.ts", "const x = 1;\n")
    assert "exports nothing" in why


def test_object_members_compare_alike_whatever_separates_them() -> None:
    a = "export type R = { count: number; sum?: number };\n"
    b = "export type R = {\n  count: number;\n  sum?: number;\n};\n"
    c = "export type R = { count: number, sum?: number, };\n"
    assert sigs(a) == sigs(b) == sigs(c)
    # A comma inside a nested generic or parameter list is not a member separator.
    d = "export type M = { f: (a: number, b: number) => Map<string, number>; };\n"
    assert sigs(d)["books.core.M"] == (
        "books.core: type M = { f: (a: number, b: number) => Map<string, number> }"
    )
    i1 = "export interface Book { title: string; author: string; }\n"
    i2 = "export interface Book {\n  title: string,\n  author: string\n}\n"
    assert sigs(i1) == sigs(i2)


def test_a_leading_union_or_intersection_bar_is_layout() -> None:
    a = "export type R = { ok: true; n: number } | { ok: false; line: number };\n"
    b = "export type R =\n  | { ok: true; n: number }\n  | { ok: false; line: number };\n"
    assert sigs(a) == sigs(b)
    c = "export function f(x: | string | number): & { a: 1 } & { b: 2 } {}\n"
    d = "export function f(x: string | number): { a: 1 } & { b: 2 } {}\n"
    assert sigs(c) == sigs(d)
    # A real union stays a union; `||` is never stripped.
    assert "string | number" in sigs(d)["books.core.f"]


def test_a_trailing_comma_in_a_list_is_layout() -> None:
    a = "export function f(a: string, b: number): Promise<[string, number]> {}\n"
    b = "export function f(\n  a: string,\n  b: number,\n): Promise<[string, number,]> {}\n"
    assert sigs(a) == sigs(b)
