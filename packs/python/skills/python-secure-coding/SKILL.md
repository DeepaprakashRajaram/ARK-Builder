---
name: python-secure-coding
description: Secure coding for Python CLI tools and libraries - untrusted input, paths, subprocesses, archives, deserialization, secrets and SQL - using the standard library.
---

# Python secure coding

Treat every input from outside the program as untrusted: command-line arguments, environment variables, file contents and names, network data, and anything a caller passes into a library. Each rule below names the safe standard-library way.

## Steps

1. **List the trust boundaries** of the task: where outside data enters, and what it can reach (files, processes, a database, output shown to others). Done when each input names what it can reach.
2. **Apply the matching rules** below at each boundary.
3. **Test the bad case** for each boundary: a path that escapes, a name with `;` or spaces, an oversized input, malformed data. Done when each rule you applied has a test that would fail without it.

## Rules

**Paths.** Resolve, then check the result stays inside the allowed folder:

```python
base = base_dir.resolve()
target = (base / user_name).resolve()
if not target.is_relative_to(base):
    raise ValueError(f"path escapes {base}: {user_name}")
```

Refuse absolute paths and `..` from users. Do not follow links where it matters (`Path.is_symlink()`).

**Subprocesses.** Pass a list of arguments, never one string, and never `shell=True` with any outside text. Put `--` before user-supplied file names so they cannot be read as options. Set `timeout=`.

**Archives.** Extract tar files with `tarfile`'s `filter="data"` (Python 3.12+), which refuses absolute paths, `..`, links out of the folder and device files. For zip files, check each member's resolved path as above before writing it.

**Deserialization.** Never `pickle`, `marshal` or `eval` data from outside. Use `json`, then check the shape (`isinstance`) and build typed objects. Never `eval` or `exec` any outside text.

**SQL.** Always use placeholders: `conn.execute("SELECT * FROM t WHERE name = ?", (name,))`. Never build SQL with f-strings or `%`.

**Secrets.** Never hard-code a key, token or password, and never print or log one. Read them from the environment and fail clearly if missing. Use `secrets` for tokens and `hmac.compare_digest` to compare them; `random` is not for security.

**Sizes and time.** Bound what you read (`read(limit)`, line counts, recursion depth) and how long you wait. A regular expression applied to outside text should not nest quantifiers like `(a+)+`.

**Files you write.** Use `tempfile` for temporary files. Write to a temporary file in the same folder, then `os.replace` it into place, so a crash never leaves half a file.

**Errors.** Show users a short message without stack traces, internal paths or secrets. Keep the detail in an exception chain (`raise ... from exc`) for debugging.

## Never

- Disable a check to make a test pass.
- Catch an exception and continue silently: ARK's lint rejects swallowed errors.
- Add a third-party security package unless the approved plan names it.
