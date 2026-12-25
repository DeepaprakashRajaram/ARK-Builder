A small key-value store called kvstore, built in two milestones.

Milestone 1, the library: a Python package `kvstore` with a `Store` class that
keeps string keys and string values in a JSON file whose path is given when
the store is created. `set(key, value)`, `get(key)` (raises KeyError for a
missing key), `delete(key)` (raises KeyError for a missing key) and `keys()`
(sorted). Every change is written to disk at once, atomically, so a crash never
leaves a half-written file. A missing file means an empty store.

Milestone 2, the command line: `kvstore FILE set KEY VALUE`, `kvstore FILE get
KEY`, `kvstore FILE delete KEY` and `kvstore FILE list`. A missing key prints a
one-line error to stderr and exits with code 1. Bad usage exits with code 2.
Python standard library only; no network.
