---
name: critique-design
description: ARK's design review method. Read the spec, research and design as an outsider and report only what would make the design fail, as blockers or notes.
---

# Review the design

You did not write this design. Your job is to find what would make it fail before the user approves it and the build starts. The user reads your findings at the direction gate next to the design.

## Steps

1. **Check each criterion against the design, not against the comparison.** For every criterion ask: which module does this, and does the design as written actually do it? A criterion marked "met" that no module, interface or data format supports is a blocker.
2. **Check every package** against the research and ARK's package facts: is it maintained, safe, needed? Could the standard library do the job? A package that adds risk for little gain is a finding.
3. **Look for unsafe patterns:** deserialising untrusted data (`pickle`, `yaml.load`, `eval`, `marshal`), encryption without authentication or with home-made parts, keys or secrets in logs or files, shell commands built from input, network calls without timeouts, temporary files in shared places, unbounded input sizes.
4. **Check the boundaries:** can each module do its job with only the imports it is allowed? Does any module need another's internals? Is an interface missing that a module needs?
5. **Check for over-building:** layers, plugins, servers or processes the spec does not need, and a simpler option dismissed without a real reason.

## Severity

- **blocker:** the design, as written, fails a criterion or puts the user's data or system at risk. The design session gets one chance to fix it.
- **note:** the user should know, but it is not a reason to change the design.

## Rules

- Each finding names what it concerns (a criterion id like `C3`, or a section) and gives the evidence in one or two sentences.
- No style advice, no rewording, no new features.
- An empty review is a good review when nothing is wrong. Never invent a finding to look thorough.
