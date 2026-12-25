Add a way to edit a note. `PUT /notes/N` with a body `{"text": "..."}` changes
note N's text and answers 200 with the updated note `{"id": N, "text": "..."}`.
Its errors are the same as creating a note: a body that is not JSON, has no
string `text`, or an empty `text` after trimming answers 400 with
`{"error": "text is required"}`, and a note that does not exist answers 404
with `{"error": "not found"}`. Everything that already works stays as it is.
