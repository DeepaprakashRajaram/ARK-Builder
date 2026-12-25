---
name: review-failure
description: How the lead reviews a failed attempt. Find the root cause in ARK's failure record and the diff, then write complete new instructions for the next attempt without writing the code.
---

# Review a failed attempt

A worker's attempt failed ARK's verification. The next attempt is a fresh session that knows only what you write. Your instructions are the whole difference between a repeat failure and a fix.

## Steps

1. **Read the failure record completely:** which check failed, the failing test names and their assertion messages, integrity findings, and the worker's last failed command. Done when you can state the first failure in one sentence.
2. **Find the root cause, not the symptom.** Trace the failing value back to where it is produced. Compare the diff with the spec and the plan's signatures. Name one cause and the evidence for it. If there are two independent causes, name both.
3. **Check the usual suspects:**
   - a signature or name that differs from the plan or the test;
   - an edge case the instructions did not mention;
   - a file changed outside the write-set, or a protected test touched (ARK restores and rejects it);
   - an import of a package the project does not have;
   - a suppression comment, skip or swallowed error (ARK's lint rejects them);
   - a test that is itself wrong, in which case say so plainly: the user may need to rule on it.
4. **Write the new instructions:** what went wrong in one or two sentences, the exact change to make and in which files, the edge cases to handle, and how to confirm (which tests must pass). Done when the instructions stand alone without the failure record.

## Rules

- **Do not write the implementation.** Name signatures, values and cases; the worker writes the code.
- **Be specific:** "`parse('')` must raise `ValueError('empty input')`; the test expects that message", not "handle empty input".
- **Do not repeat the original instructions** unless something in them was wrong. Then say what was wrong.
- **If the same cause failed twice,** say that the approach, not the detail, needs to change.
