"""The security review session's prompt and tool (B7).

A finding counts only with a test that fails on the code as it is, because
the security property does not hold. ARK runs the test and keeps the finding
only then, so the review cannot add work on an opinion alone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ark.agent.direction import UNTRUSTED_NOTE, untrusted
from ark.agent.prompt import PromptParts, build_session_prompt

SUBMIT_FINDINGS = "submit_findings"
#: Sources shown in full, at most; a larger project is listed and shown in part.
MAX_SOURCE_CHARS = 120_000

FINDINGS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "description": "The whole test file, one test per finding; empty when none.",
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "test": {"type": "string", "description": "The test's name."},
                    "title": {"type": "string"},
                    "severity": {"type": "string", "enum": ["critical", "high", "medium"]},
                    "why": {"type": "string", "description": "How it can be exploited."},
                },
                "required": ["test", "title", "severity", "why"],
            },
        },
    },
    "required": ["content", "findings"],
}

_RULES = """You are ARK's security reviewer. Read the code of a project ARK built and find
security problems an attacker or careless input could exploit: injection
(SQL, shell, path traversal, template), unsafe deserialization, missing input
limits, error responses that leak internals, missing security headers,
unsafe defaults (listening on every interface, debug on), secrets in code,
broken access checks, and unsafe file handling.

- A finding counts only with a test that FAILS on the code as it is, because
  the property does not hold (an assertion), and would pass once it is fixed.
  ARK runs your file on the current code: a test that passes, or fails for
  another reason (an import, a name, a syntax error), is refused.
- One test per finding, named `test_sec_<n>_<what>` in order, each using only
  the project's public names. No network: start servers on 127.0.0.1, port 0.
  No skips, no suppression comments, no real secrets.
- Report only real, exploitable problems with medium severity or more, not
  style or theory. Finding nothing is a good result: send `content: ""` and
  no findings.
- The tests become part of the project: the builders must make them pass
  without changing them, so test the security property, not one fix for it.
"""

_TS_NOTE = (
    "TypeScript: node:test and node:assert/strict; name each test `test_sec_<n>_<what>` "
    "in `test(...)`; import project files with their `.ts` extension."
)
_PY_NOTE = "Python: pytest; plain `assert`; import the project's packages from `src/`."
_TOFU_NOTE = (
    'Terraform: one `.tftest.hcl` file in tests/ that starts with `mock_provider "aws" {}`; '
    '`run "test_sec_<n>_<what>"` blocks asserting on a module\'s outputs.'
)
_RUST_NOTE = (
    "Rust: one integration test file in tests/; `#[test] fn test_sec_<n>_<what>()`; "
    "use the crate's modules as `<crate>::module`."
)
_GO_NOTE = (
    "Go: `package acceptance`, the testing package; name each test `TestSec<n>_<what>` "
    "(not test_sec_); import project packages as `<module>/src/<package>`."
)


def security_prompt(
    *,
    title: str,
    spec: str,
    architecture: str,
    sources: Mapping[str, str],
    test_file: str,
    language: str,
    skills_section: str,
    problems: Sequence[str] = (),
) -> str:
    shown: list[str] = []
    total = 0
    for path, text in sorted(sources.items()):
        if total + len(text) > MAX_SOURCE_CHARS:
            shown.append(f"`{path}`: not shown ({len(text)} characters; the project is large)")
            continue
        total += len(text)
        shown.append(f"`{path}`:\n" + untrusted(path, text))
    parts = [
        f"Project: {title}. Your test file is `{test_file}`.",
        "The approved spec:\n" + spec,
        "The approved design:\n" + architecture,
        UNTRUSTED_NOTE,
        "The source as built:\n\n" + "\n\n".join(shown),
    ]
    if problems:
        parts.append(
            "Your last file was refused for these reasons:\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    return build_session_prompt(
        PromptParts(
            system_rules=_RULES,
            tools_summary=f"- {SUBMIT_FINDINGS}: send the findings and their test file. ARK "
            "runs it on the current code and replies with problems or 'Accepted'.",
            pack_guidance={
                "typescript": _TS_NOTE,
                "go": _GO_NOTE,
                "rust": _RUST_NOTE,
                "terraform": _TOFU_NOTE,
            }.get(language, _PY_NOTE),
            skills_summary=skills_section,
            task_brief="\n\n".join(parts),
            design_and_ledger="",
            snapshot_text="",
            conversation="",
        )
    )


__all__ = ["FINDINGS_SCHEMA", "MAX_SOURCE_CHARS", "SUBMIT_FINDINGS", "security_prompt"]
