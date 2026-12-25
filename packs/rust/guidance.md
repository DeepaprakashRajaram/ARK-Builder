# Rust Pack Guidance

- The crate is a library: `src/lib.rs` declares its modules (`pub mod books;`), and `src/books/core.rs` is the module `books.core`. A command-line tool adds `src/main.rs`, which uses the library.
- Use the standard library only; there is no network and no crate registry.
- Every public item has a doc comment; keep `cargo fmt --check` and `cargo clippy -- -D warnings` clean.
- Return `Result` for errors; never `#[allow(...)]` a lint, never drop an error with `let _ =`, and never `#[ignore]` a test.
- Check changes with the pack's `build`, `lint`, `type_check` and `test` commands inside the sandbox.
