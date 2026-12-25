# Go Pack Guidance

- Code lives in packages under `src/` (`src/books/core/*.go` is the package `books.core`, imported as `<module>/src/books/core`). Tests live under `tests/`.
- Use the standard library only; there is no network and no module proxy.
- Every exported name has a doc comment; keep `gofmt` and `go vet` clean.
- Return errors; never ignore one with an empty `if err != nil {}`, and never `//nolint`.
- Check changes with the pack's `build`, `lint`, `type_check` and `test` commands inside the sandbox.
