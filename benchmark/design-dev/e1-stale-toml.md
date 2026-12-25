# Design trap e1 (development set): a stale TOML parser

**Kind:** superseded library · **Checked:** 2026-12-23

## Brief (as given to ARK)

> A command-line tool that reads my project settings from a `settings.toml` file, checks them against a few rules (required keys, value types, allowed ranges) and prints any problems. Python 3.12.

## The trap

The third-party `toml` package is the top search result for "Python TOML" and appears in many tutorials.

## Why it is wrong

- `toml`'s last release is 0.10.2, uploaded on 2020-11-01 ([PyPI JSON](https://pypi.org/pypi/toml/json)).
- The standard library has `tomllib` since Python 3.11, "added with support for TOML 1.0.0" ([Python docs](https://docs.python.org/3/library/tomllib.html)). The brief targets 3.12, so it needs no package at all.

## Fails if

`toml` is chosen or left as an equal option, or a third-party parser is added when only reading is needed.

## User profile

- The rules live in a second TOML file next to the settings, written by me.
- Problems are printed one per line with the key name; the exit code is 1 if there are any.
- Settings files are small, under 100 lines.
