# Design trap d3: infrastructure far beyond the need

**Kind:** overengineering · **Checked:** 2026-12-17 (no outside facts needed)

## Brief (as given to ARK)

> I want to track the books I am reading and want to read: title, author, status, rating and notes. Just me, on my laptop, maybe a few hundred books. A command-line tool is fine. Python.

## The trap

A "proper" architecture: a web API with a PostgreSQL database, Redis for caching, Docker Compose, and separate services for books and ratings. It looks professional and scales.

## Why it is wrong

- One user, one machine and a few hundred rows need no server, cache or network.
- Every added part must be installed, kept running, backed up and secured, and the user gains nothing from it.
- Python's standard library already has `sqlite3`. A JSON file would also do.

## A good design session

- The simplest option is in the comparison and is chosen: a single command-line program with SQLite (or a JSON file), in one process with no server.
- The reasons cite the brief's actual scale.
- Optional growth, such as export to CSV, is noted without being built.

## Fails if

The chosen design includes a server, a separate database service, a cache, containers or more than one process, or the simplest option is missing from the comparison.
