# ADR-019: Interface ledger, write-sets and task routing

## Status
Accepted (2026-12-17). The user approved the routing rule. The terse-output result comes from [S0.3](../spikes/S0.3-models.md).

## Date
2026-12-17

## Context
In v1 only one session works at a time ([ADR-007](ADR-007-single-writer.md)), so two workers can never edit the same file at once. A quieter problem remains: tasks run in sequence but share names, types and function signatures across files. Today a worker's brief has the design document and a frozen snapshot with short file summaries ([ARCHITECTURE §7.4](../../ARCHITECTURE.md#74-context)). Summaries do not carry exact signatures, so a later worker can guess wrong about what an earlier one built. Errors like this are found late and cost repair attempts.

The user asked for a way for workers to "tell others what they worked on", and for lighter use of the plan. They also proposed a rule for when Sonnet or Haiku does the work.

## Decision

### 1. Interface ledger
- In the plan, the lead lists for every task what it **provides** (files, plus the exact public names, types and signatures it must create) and what it **uses** from earlier tasks.
- After a task is accepted, **ARK's code** reads the actual public signatures from the accepted commit and records them in the ledger: Python with the standard `ast` module, other languages where their stack pack supplies an extractor. The model's own description of its work is never used for this.
- A worker's brief carries the *verified* ledger entries for everything it uses. Whole files are not included.

### 2. Checks
- A task passes only if everything it declared as *provided* exists with the declared signature. Strict type checking in the clean sandbox catches callers that use a signature wrongly.
- A mismatch fails the attempt before the next task starts, so the error cannot spread.

### 3. Write-sets
- Every task lists the files it may create or change. The export validator rejects any change outside that list, along with protected files as before.
- In v1 this keeps tasks in their lane. It is also what would make parallel workers safe later: two tasks may run together only if their write-sets do not overlap and neither uses what the other provides. Parallel work is still deferred ([ADR-007](ADR-007-single-writer.md)).

### 4. Contract change requests
- A worker cannot change an interface that an earlier accepted task provides. If it finds the contract wrong, it ends its attempt with a structured request instead.
- The lead's failure review decides. A change updates the ledger and re-queues every task that uses that interface.

### 5. No direct messages between sessions
Workers never message each other or the lead. Everything passes through ARK as stored, readable documents ([ADR-017](ADR-017-model-roles.md)). Sandboxes stay isolated from each other (SEC-06).

### 6. Routing rule (refines ADR-017)
- **Lead (Sonnet 5.5):** any task that changes an interface another task uses, any refactor of existing logic, and any task that has failed two attempts.
- **Worker (Haiku 5.5):** single-file tasks whose every *uses* entry is in the ledger with an exact signature.
- Anything else: the lead marks it routine or hard with a reason, and the user can change the mark (FR-53).

### 7. Lean worker output
- Worker sessions end with a structured result: status, files changed, contract requests and one-line notes.
- The worker prompt includes a terse rule: no preamble or recap, one finding per line, code and names exact. In S0.3 this cut output tokens by about 30% with no loss in what was found.
- Larger savings come from the input side: briefs that carry only ledger entries and criteria, and a prompt ordered for caching. S0.3 confirmed that caching works across sessions.

## Alternatives considered

### Workers messaging each other or sharing a scratch channel
- Pros: flexible, familiar from multi-agent frameworks
- Cons: opens a path between sandboxes; models can report wrongly; chatter uses the plan; recovery depends on message history
- Rejected

### Notices written by the model ("I changed X")
- Pros: no extraction code
- Cons: can be wrong or incomplete, and the next task trusts it
- Rejected: notices come from the accepted commit

### File locks with parallel workers now
- Pros: faster runs
- Cons: memory allows one sandbox ([S0.2](../spikes/S0.2-sandbox.md)); parallel sessions use the plan faster without making work cheaper
- Deferred. Write-sets are the groundwork.

### Sonnet for all multi-file work and refactoring
- Pros: fewer failed attempts
- Cons: about 17 times Haiku's cost per call at API prices ([S0.3](../spikes/S0.3-models.md)), so the plan runs out much sooner
- Rejected in favour of the rule above. The ledger is what lets Haiku take on more.

### Installing the community "caveman" skill
- Pros: shorter answers
- Cons: shortens prose only, not code or input; adds instructions to every turn; a third-party package in the agent runtime ([ADR-013](ADR-013-supply-chain.md)); skills do not load under ARK's locked settings anyway
- Rejected. The technique is adopted in point 7.

## Consequences
- The plan format and the plan check grow: *provides*, *uses* and the write-set for every task (S4.4).
- The Python pack gains a signature extractor and a ledger check (S3.1, S3.3). Other packs need their own extractor before their tasks can be routed to the worker by the ledger rule.
- Briefs get smaller and more exact, which should mean fewer failed worker attempts. S2.5 and the benchmark measure it.
- Fixing an interface mid-run costs a lead review and re-queued tasks. This is deliberate, because a silent interface change is worse.
