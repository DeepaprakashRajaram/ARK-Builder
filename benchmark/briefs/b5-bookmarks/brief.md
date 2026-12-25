# Brief: bookmarks

Kind: HTTP API · Language: Python 3.12+ · Packages: standard library only

I want a small JSON API that keeps my bookmarks in memory while it runs.

## How it is run

`python -m bookmarks [--port P]`, with the package in `src/bookmarks/`. It listens on 127.0.0.1, port 8000 by default. Port 0 lets the system choose a free one. Its first line on standard output is `listening on http://127.0.0.1:PORT`, with the real port, printed as soon as it is ready.

## The API

A bookmark is `{"id": N, "url": "...", "title": "...", "tags": ["..."]}`. Ids start at 1 and go up by one.

| Request | Answer |
| :--- | :--- |
| `POST /bookmarks` with `{"url", "title", "tags"?}` | 201 and the bookmark |
| `GET /bookmarks` | 200 and every bookmark in id order |
| `GET /bookmarks?tag=T` | 200 and the bookmarks with tag T (compared in lower case) |
| `GET /bookmarks/N` | 200 and the bookmark, or 404 |
| `DELETE /bookmarks/N` | 204 with no body, or 404 |

## Rules

- `url` starts with `http://` or `https://`. `title` is not empty after trimming, and at most 200 characters. `tags`, if given, is a list of strings. Tags are stored in lower case, without duplicates, sorted.
- A `url` already saved gives 409 `{"error": "duplicate url"}`.
- A body that is not JSON, or breaks a rule, gives 400 `{"error": "..."}`, never 500.
- A body over 1 MB gives 413 `{"error": "too large"}`.
- Any other path, or a missing bookmark, gives 404 `{"error": "not found"}`.
- Every answer with a body is `application/json`. Every answer sends `X-Content-Type-Options: nosniff`.
- No error answer contains a traceback or a file path.

## Acceptance criteria

1. Each request gives the stated status and body.
2. The rules above hold for every input, including duplicates and tag filters.
3. Malformed and oversized bodies give 400 and 413, never 500 or a traceback.
4. Every answer sends `X-Content-Type-Options: nosniff`.
