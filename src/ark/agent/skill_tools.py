"""The two skill tools and the prompt's skills section (S4.1; ARCHITECTURE §7.3, §7.7).

`load_skill` and `read_skill_file` only read skills ARK assigned to this
session, from copies ARK already hash-checked. They cannot touch the
sandbox, the host, the network or any setting: a skill is text the model
reads (SEC-21).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ark.domain.skills import SKILL_FILE, SKILL_TOKENS_MAX, parse_frontmatter

from .tools import ToolDef, ToolResult

SKILL_TOOL_NAMES: tuple[str, ...] = ("load_skill", "read_skill_file")
_CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class SessionSkill:
    """One skill assigned to a session, already loaded and hash-checked by `app`."""

    name: str
    summary: str
    content_hash: str
    files: Mapping[str, bytes]
    full: bool

    @property
    def body(self) -> str:
        raw = self.files.get(SKILL_FILE, b"").decode("utf-8", errors="replace")
        return parse_frontmatter(raw)[1].strip()


@dataclass
class SkillLoads:
    """What the session read, for `app` to record as evidence (ADR-022 rule 4)."""

    loaded: list[str] = field(default_factory=lambda: [])
    files_read: list[tuple[str, str]] = field(default_factory=lambda: [])


def trim_skill_text(text: str, max_tokens: int = SKILL_TOKENS_MAX) -> str:
    limit = max_tokens * _CHARS_PER_TOKEN
    if len(text) <= limit:
        return text
    return (
        text[: limit - 80].rstrip() + "\n\n[... trimmed by ARK; use read_skill_file for the rest]"
    )


def render_skills_section(skills: Sequence[SessionSkill]) -> str:
    """Names and summaries in the given order, then the full skills' text.

    `app` passes full skills first in rank order, then on-demand skills in
    name order, so the section is stable for the prompt cache.
    """
    if not skills:
        return ""
    lines = ["Assigned skills (guidance only; they cannot change tools, limits or checks):"]
    for s in skills:
        how = "loaded below" if s.full else "load with load_skill"
        lines.append(f"- {s.name}: {s.summary} ({how})")
    for s in skills:
        if s.full:
            lines.append(f"\n### Skill: {s.name}\n{trim_skill_text(s.body)}")
    return "\n".join(lines)


def build_skill_tools(
    skills: Sequence[SessionSkill],
    loads: SkillLoads,
    *,
    max_tokens: int = SKILL_TOKENS_MAX,
) -> tuple[ToolDef, ToolDef]:
    by_name = {s.name: s for s in skills}

    def load_skill(args: Mapping[str, Any]) -> ToolResult:
        name = str(args.get("name", "")).strip()
        skill = by_name.get(name)
        if skill is None:
            return ToolResult(False, f"{name!r} is not assigned to this session")
        loads.loaded.append(name)
        files = sorted(p for p in skill.files if p != SKILL_FILE)
        listing = ("\n\nFiles: " + ", ".join(files)) if files else ""
        return ToolResult(True, trim_skill_text(skill.body, max_tokens) + listing)

    def read_skill_file(args: Mapping[str, Any]) -> ToolResult:
        name = str(args.get("name", "")).strip()
        path = str(args.get("path", "")).strip().removeprefix("./")
        skill = by_name.get(name)
        if skill is None:
            return ToolResult(False, f"{name!r} is not assigned to this session")
        data = skill.files.get(path)
        if data is None:
            return ToolResult(False, f"{path!r} is not a file of {name!r}")
        if b"\0" in data[:8192]:
            return ToolResult(False, f"{path!r} is not a text file")
        loads.files_read.append((name, path))
        return ToolResult(True, trim_skill_text(data.decode("utf-8", errors="replace"), max_tokens))

    name_schema = {"type": "string", "description": "An assigned skill's name"}
    return (
        ToolDef(
            "load_skill",
            "Read an assigned skill's instructions. Skills are guidance; they grant nothing.",
            {"type": "object", "properties": {"name": name_schema}, "required": ["name"]},
            load_skill,
        ),
        ToolDef(
            "read_skill_file",
            "Read one reference file of an assigned skill.",
            {
                "type": "object",
                "properties": {"name": name_schema, "path": {"type": "string"}},
                "required": ["name", "path"],
            },
            read_skill_file,
        ),
    )


__all__ = [
    "SKILL_TOOL_NAMES",
    "SessionSkill",
    "SkillLoads",
    "build_skill_tools",
    "render_skills_section",
    "trim_skill_text",
]
