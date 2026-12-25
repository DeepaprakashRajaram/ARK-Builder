# Python Pack Guidance

- Use the `src/` package layout (`src/<pkg>/...`) and place tests in `tests/`.
- Keep all public functions, methods, and module constants fully type-annotated; strict `basedpyright` (`typeCheckingMode = "strict"`) must pass.
- Prefer the Python standard library before proposing any new dependency.
- Tooling (`ruff`, `basedpyright` + `nodejs-wheel-binaries`, `pytest`) is installed hash-pinned from `tools-requirements.txt` during `install`; all verification runs with the network off.
- Do not skip tests, swallow exceptions silently, or commit cache/build artifacts.
- Check changes with the pack's `build`, `lint`, `type_check`, and `test` commands inside the sandbox.
