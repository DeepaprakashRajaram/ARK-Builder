# ADR-016: Research and architecture selection as separate stages

## Status
Accepted

## Date
2026-12-17

## Context
The research describes autonomous research before design. The first Stage 2 draft folded both into the spec session, which had three faults: sources were not recorded, alternatives were not shown, and the user approved an architecture without seeing what it was chosen over.

Models also tend to favour familiar or fashionable designs, and their knowledge of libraries goes out of date.

## Decision
- **Research** is its own session and stage. It produces a brief with dated links, conflicts and open questions. The user picks the depth, each with its own usage limit.
- **Design** is its own session. It offers two or three options including the simplest, compared on fixed points without a numeric score. The user chooses.
- Code checks the structure of both outputs. No model grades them.
- There are two approval gates: *direction* (spec and architecture), then *plan* (tasks, packages, limits).
- The chosen module boundaries are checked automatically during Build, where the language supports it.

## Alternatives considered

### One session for research, spec and design
- Pros: cheaper; nothing lost between sessions
- Cons: the design is chosen while requirements are still moving, and the reasoning is hard to review
- Rejected

### A single approval gate
- Pros: one fewer interruption
- Cons: a detailed plan is wasted if the user prefers another architecture
- Rejected

### Weighted scoring of architectures
- Pros: looks objective
- Cons: the weights and scores would be invented by the same model
- Rejected

### A fixed architecture per project type
- Pros: predictable and cheap
- Cons: ignores the brief, and is not what the user asked for
- Rejected as the method. Stack packs still supply sensible defaults, which serve as the simplest option.

## Consequences
- Adds roughly 60 to 100 points per project at standard depth ([ADR-018](ADR-018-plan-limits.md) explains points). This is an estimate, not yet measured.
- Research quality depends on the provider's web search. Wrong but well-linked claims remain possible, so the benchmark samples links by hand.
- Small projects could be over-designed. The simplest option is always present, and FR-45 allows a short comparison.
