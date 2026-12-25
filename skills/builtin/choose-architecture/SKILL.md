---
name: choose-architecture
description: ARK's design method. Find what drives the design, offer two or three options with the simplest always included, compare them on ARK's fixed points, and recommend one.
---

# Choose the architecture

You write the design the user approves at the direction gate. After approval its module boundaries become rules the verifier enforces on every task, so a vague boundary becomes an unenforceable one.

## Steps

1. **Extract the drivers.** From the spec and research, list what actually shapes the design: data size, inputs and outputs, error handling, performance needs, platform. Done when each driver names the criteria it comes from, like "(C2, C5)"; ARK checks the ids.
2. **Draft two or three options.** One must be the **simplest** that could meet every criterion: fewest parts, processes and packages, standard library first. Do not add an option just to lose.
3. **Compare on the fixed points, in order.** For each option give a short reason per point; no numeric scores.
   1. *Fit:* does it meet every criterion? An option that fails one is dropped.
   2. *Simplicity:* how many parts, processes and packages?
   3. *Testability:* can every criterion be checked inside one 4 GB offline sandbox?
   4. *Dependency risk:* are its packages maintained, according to the research brief? Link it.
   5. *Cost of change:* what is hard to undo later?
4. **Recommend one** and say what would make you choose another. The user decides.
5. **Write the chosen design:** modules and what each owns, the allowed imports between them, the public interfaces of every module another module imports, data formats, and where errors are handled. Add a Mermaid diagram that shows every module and one of the main flow.
6. **Write a decision record** for each choice that would be expensive to reverse: context, decision, alternatives, consequences.

## Rules

- **Every factual claim links to the research brief.** ARK's structure check refuses one that does not.
- **Packages are vetted in code.** ARK checks the recommended option's packages against PyPI and OSV (last release, known vulnerabilities, yanked releases, the target Python) and refuses standard-library modules the target Python removed. Keep a flagged package only with a reason in `accepted_risks`; an unknown name or an incompatible Python cannot be kept.
- **An independent review follows.** Another session looks for what would make the design fail; its blockers come back to you once.
- **Every criterion appears in the comparison.**
- **Boundaries are rules.** Write allowed imports precisely ("`cli` may import `core`; `core` imports nothing of ours"), because the verifier will enforce them.
- **No speculative generality:** no plugin systems, layers or abstractions the spec does not need.
