An HTTP API called notes, in TypeScript for Node 24, that keeps short text notes in memory,
using only the standard library.

It serves JSON. `POST /notes` with a body `{"text": "..."}` creates a note and
answers 201 with `{"id": N, "text": "..."}`; ids start at 1 and go up by one.
`GET /notes` answers 200 with the list of all notes in id order (an empty list
at first). `GET /notes/N` answers 200 with that note, and `DELETE /notes/N`
deletes it and answers 204 with no body. A note that does not exist answers
404 with `{"error": "not found"}`. A body that is not JSON, or has no string
`text`, or an empty `text` after trimming, answers 400 with
`{"error": "text is required"}`. Any other path answers 404 with
`{"error": "not found"}`.

It starts with `node src/main.ts` and listens on 127.0.0.1 port 8000 unless
`--port` gives another.
