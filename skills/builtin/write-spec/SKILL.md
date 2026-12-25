---
name: write-spec
description: ARK's spec method. Turn the brief, research and answers into numbered acceptance criteria that each name how they will be checked.
---

# Write the spec

The spec says what the finished software must do. Every task, test and verdict later traces back to its numbered criteria, so a vague criterion becomes a test nobody can write.

## Steps

1. **List the user's goals** from the brief and answers. Each skipped question is already an assumption; copy it into the spec as one.
2. **Write the criteria.** One observable behaviour each, numbered `C1`, `C2`, … Write each as what a user or caller sees: inputs, outputs, errors, files, exit codes. Done when someone else could pass or fail each one without asking you what you meant.
3. **Name the check method** for every criterion: `test` (an automated test can check it in the sandbox, offline) or `manual` (it cannot, and why). Prefer `test`; `manual` is rare.
4. **Name the source** of every criterion: `brief` or `answer` (the user asked for it), `research` (the research shows it is needed), or `safety` (it protects the user's data or prevents misuse; say what in `why`). The user sees at the gate how many criteria they did not ask for.
5. **Cover the edges.** For each criterion ask: empty input, too large, wrong type or format, missing file, permission denied, repeated call, boundary values (0, 1, max, max+1). Add a criterion when the answer matters to the user.
6. **Write what is out of scope**, so nothing is built that nobody asked for.
7. **Check scope.** If the criteria need more than about 15 tasks or 5,000 lines, propose a smaller first version and say what is cut. More than 25 criteria needs a `size_reason`.

## A good criterion

- **Testable:** names concrete values. "Rejects an empty name with exit code 2 and the message `name is required`", not "handles bad input". A vague word ("fast", "robust", "properly", "user-friendly") needs a number, quoted text or code beside it, or it is sent back.
- **Independent:** one outcome. Split any criterion with "and" in its outcome.
- **Behaviour, not design:** says what happens, never which module or class does it.
- **Grounded:** comes from the brief, an answer, or the research. Add one the user did not ask for only to protect their data or prevent misuse, and say why; other good ideas go out of scope.

ARK checks numbering, check methods, sources, vague words and size in code. Your job is that each criterion is clear, testable and wanted.
