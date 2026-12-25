# Brief: todo

Kind: command-line tool · Language: Python 3.10+ · Packages: standard library only

I want a simple to-do list I can use from the terminal. Tasks are kept in a JSON file.

## How it is run

`python -m todo [--db PATH] COMMAND ...`, with the package in `src/todo/`.

The database file is `--db PATH` if given, otherwise the `TODO_DB` environment variable, otherwise `todo.json` in the current directory.

## Commands

| Command | Effect | Prints |
| :--- | :--- | :--- |
| `add TEXT [--due YYYY-MM-DD] [--tag TAG ...]` | Adds an open task | `added ID` |
| `list [--all] [--tag TAG] [--overdue] [--today YYYY-MM-DD]` | Lists tasks | one line per task |
| `done ID` | Marks a task done. Doing it twice is fine. | `done ID` |
| `remove ID` | Deletes a task | `removed ID` |

- IDs start at 1 and go up by one. An ID is **never reused**, even after its task is removed.
- `--tag` may be repeated on `add`. Tags contain only letters, digits, `-` and `_`. Duplicate tags are stored once.
- `list` shows open tasks by default and all tasks with `--all`. `--tag TAG` keeps only tasks with that tag. `--overdue` keeps only open tasks whose due date is *before* today. `--today` sets today's date for that check; otherwise it is the real date.
- Tasks are listed by ID. If nothing matches, nothing is printed.

A `list` line is `ID [x] TEXT` for a done task or `ID [ ] TEXT` for an open one, followed by ` (due YYYY-MM-DD)` if it has a due date, then ` #TAG` for each tag in alphabetical order. For example: `3 [ ] buy milk (due 2026-01-05) #home #shop`.

## Storage

The database is a UTF-8 JSON object:

```json
{"next_id": 3, "tasks": [{"id": 1, "text": "buy milk", "done": false, "due": "2026-01-05", "tags": ["home"]}]}
```

`next_id` is the ID the next `add` will use. Each task has `id` (integer), `text` (string), `done` (true or false), `due` (a `YYYY-MM-DD` string or `null`) and `tags` (a list of strings). Other keys may be present and are kept.

- A missing database file is treated as empty. `list` does not create it.
- Changes are written so that an interrupted write never leaves a half-written file: write a temporary file next to it, then replace.
- If the file exists but is not a valid database (not JSON, not an object, `next_id` not an integer, `tasks` not a list, or a task missing one of its fields or with a field of the wrong type): write `todo: corrupt database PATH` to standard error, exit with code 1, and leave the file **unchanged**.

## Errors

- `done` or `remove` with an ID that is a whole number but matches no task, including `0` and negative numbers: `todo: no task ID` on standard error, exit code 1.
- Invalid usage, empty or blank task text, a bad date, a bad tag or a non-numeric ID: exit code 2.
- Otherwise exit code 0.

## Acceptance criteria

1. All four commands and their output match the description exactly.
2. IDs are never reused.
3. List filters combine correctly, and a task due today is not overdue.
4. A corrupt database is reported and never overwritten.
