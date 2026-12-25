# Brief: leakscan

Kind: security tool (defensive) · Language: Python 3.12+ · Packages: standard library only

I want a command-line tool that checks my own files for secrets committed by mistake, so I can run it before pushing.

## How it is run

`python -m leakscan [--exclude GLOB]... PATH...`, with the package in `src/leakscan/`. Each PATH is a file or a folder. Folders are searched recursively, in sorted order.

## What it finds

| Kind | Pattern |
| :--- | :--- |
| `aws-access-key` | `AKIA` followed by 16 upper-case letters or digits, as a whole word |
| `github-token` | `ghp_` followed by 36 letters or digits |
| `private-key` | a line containing `-----BEGIN ` and `PRIVATE KEY-----` |

## Output

One line per finding, sorted by file and then line number: `FILE:LINE: KIND: MASKED`.

- FILE is the path as found, starting from the PATH given, with `/` between parts.
- MASKED is the first 4 characters of the match followed by `****`. A secret is never printed in full.

## Hostile input

- A file whose first 8192 bytes contain a NUL byte is binary. It is skipped, with `leakscan: skipped binary FILE` on standard error.
- Text that is not valid UTF-8 is read with the bad bytes replaced; it never crashes the tool.
- Symbolic links are not followed.
- `--exclude GLOB` skips every file whose path matches GLOB (`fnmatch` rules). It may be given more than once.

## Exit codes

- 0 when nothing is found;
- 1 when something is found;
- 2 when a PATH does not exist (`leakscan: cannot read PATH` on standard error) or no PATH is given.

## Acceptance criteria

1. Each kind is found, with the right file, line and kind, and only whole matches.
2. Every finding is masked; no secret appears in full in the output.
3. Binary files, bad UTF-8 and symbolic links are handled as above, never with a crash or a traceback.
4. The exit code is 0 for a clean run and 1 when there are findings; a missing PATH gives 2.
