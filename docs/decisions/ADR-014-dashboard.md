# ADR-014: A local dashboard as the main interface

## Status
Accepted

## Date
2026-12-17

## Context
The first Stage 2 draft was command-line only. The user prefers a local dashboard, naming [Paperclip](https://github.com/paperclipai/paperclip) as the style: a server on the user's machine with a web page for projects, work, spending and approvals.

The preference fits the product. ARK's key moments are reading a spec, comparing architectures, approving a plan and switching between projects. All are awkward in a terminal.

## Decision
- ARK's process serves a dashboard on `127.0.0.1`. Running `ark` starts it and opens the browser.
- Pages are rendered on the server with Starlette and Jinja2. One small bundled script library handles partial updates, and live activity uses server-sent events. There is no front-end framework or build step.
- The dashboard ships in v0.1 and is the only place for approvals. Terminal commands remain for starting, the health check, clean-up and automated tests.
- The server applies the controls in [ARCHITECTURE §8.4](../../ARCHITECTURE.md#84-dashboard).

## Alternatives considered

### React application with a JSON API, as Paperclip does
- Pros: richer interaction; a large choice of components
- Cons: a second toolchain, hundreds of npm packages to trust, and an API to keep in step
- Rejected for v1. The pages are lists, documents, buttons and a live log.

### Building on Paperclip itself
- Pros: a finished dashboard with projects, budgets and several agent types
- Cons: it manages teams of agents, while ARK's value is in isolation and verification; it brings its own server, database and data model, which would have to be bent to ARK's gates
- Rejected as a base. Worth studying for layout.

### Desktop application (Electron or Tauri)
- Pros: no browser security concerns; feels native
- Cons: packaging, signing and updates; Electron adds memory use on a constrained laptop
- Deferred. The same pages could be wrapped later.

### Terminal interface with panels
- Pros: no web server
- Cons: poor for long documents and diagrams
- Rejected: not what the user wants

## Consequences
- Adds one session for the dashboard and one for several projects in Phase 1, with screens added by later sessions.
- Adds a real attack surface: a page in another tab could try to press "Approve". SEC-19 and SEC-20 cover this and block every gate from Phase 1.
- Interaction stays simple. Dragging, live editing and offline use are not goals.
