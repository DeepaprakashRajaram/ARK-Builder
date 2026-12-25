"""Skills: content hash, import scan, cards and selection rules (S4.1).

PRD FR-47 to FR-50; ADR-015 and ADR-022; ARCHITECTURE §7.7.

Pure functions only. A skill is a set of files with a `SKILL.md` at the top.
It is guidance: nothing here, and nothing a skill says, can add a tool,
open the network, approve, change a limit or a verdict (SEC-21).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from .values import Stage

SKILL_FILE = "SKILL.md"
#: ADR-015 / FR-49: skills per non-tiny session, and how many load in full.
MIN_ASSIGNED = 5
MAX_ASSIGNED = 7
MAX_FULL = 3
#: ARCHITECTURE §7.7: the most text one loaded skill may add.
SKILL_TOKENS_MAX = 8000
#: ADR-015: the whole prompt is measured against this cap.
PROMPT_TOKEN_CAP = 80_000
#: Import limits; a skill is guidance, not a project.
MAX_SKILL_FILES = 400
MAX_SKILL_BYTES = 16 * 1024 * 1024
ANY_STACK = "any"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_TEXT_SUFFIXES = (
    ".md",
    ".txt",
    ".py",
    ".sh",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".csv",
    ".html",
    ".css",
    ".sql",
    ".mmd",
    ".ps1",
    ".cfg",
    ".ini",
    ".xml",
)
_SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".ps1")


def estimate_tokens(text: str) -> int:
    """Rough token count (4 characters per token), used for budgets only."""
    return (len(text) + 3) // 4


def skill_hash(files: Mapping[str, bytes]) -> str:
    """Content hash of a skill: every path and every byte, order-independent."""
    outer = hashlib.sha256()
    for path in sorted(files):
        outer.update(path.encode("utf-8") + b"\0")
        outer.update(hashlib.sha256(files[path]).digest())
    return outer.hexdigest()


# ---------------------------------------------------------------- frontmatter


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split `SKILL.md` into its frontmatter (top-level keys only) and body.

    Handles the subset skills use: `key: value`, quoted values, and `|` / `>`
    blocks or indented continuation lines. Nested keys are kept as raw text
    under their top-level key. Returns `({}, text)` without frontmatter.
    """
    lines = text.removeprefix("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text
    meta: dict[str, str] = {}
    key: str | None = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] not in " \t" and ":" in raw:
            key, _, value = raw.partition(":")
            key = key.strip()
            value = value.strip()
            meta[key] = "" if value in ("|", ">", "|-", ">-") else _unquote(value)
        elif key is not None:
            meta[key] = (meta[key] + " " + raw.strip()).strip()
    return meta, "\n".join(lines[end + 1 :]).lstrip("\n")


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1].replace("''", "'") if value[0] == "'" else value[1:-1]
    return value


# ---------------------------------------------------------------- import scan


class FlagCode(StrEnum):
    # Blocking: the skill cannot be imported.
    NO_SKILL_FILE = "no_skill_file"
    BAD_FRONTMATTER = "bad_frontmatter"
    HIDDEN_TEXT = "hidden_text"
    BINARY_FILE = "binary_file"
    TOO_LARGE = "too_large"
    BAD_PATH = "bad_path"
    # Warnings: shown on review and kept on the card (FR-48).
    TOOL_GRANT = "tool_grant"
    USER_ONLY = "user_only"
    MCP = "mcp"
    SUBAGENTS = "subagents"
    SLASH_COMMAND = "slash_command"
    PLUGIN_FILES = "plugin_files"
    NETWORK_SCRIPT = "network_script"
    NEW_PACKAGES = "new_packages"
    SUPPRESSIONS = "suppressions"
    GIT_COMMANDS = "git_commands"
    HOST_PATHS = "host_paths"
    SCRIPTS = "scripts"
    COPYLEFT = "copyleft"
    OVERSIZE = "oversize"


BLOCKING_FLAGS: frozenset[FlagCode] = frozenset(
    {
        FlagCode.NO_SKILL_FILE,
        FlagCode.BAD_FRONTMATTER,
        FlagCode.HIDDEN_TEXT,
        FlagCode.BINARY_FILE,
        FlagCode.TOO_LARGE,
        FlagCode.BAD_PATH,
    }
)


@dataclass(frozen=True)
class SkillFlag:
    code: FlagCode
    path: str
    detail: str

    @property
    def blocking(self) -> bool:
        return self.code in BLOCKING_FLAGS

    def render(self) -> str:
        kind = "BLOCKED" if self.blocking else "warning"
        return f"[{kind}: {self.code.value}] {self.path}: {self.detail}"


# Patterns are looked for in prose (SKILL.md and reference docs); script
# patterns only in scripts. Each match is a warning the user reads, not proof.
_PROSE_CHECKS: tuple[tuple[FlagCode, re.Pattern[str], str], ...] = (
    (
        FlagCode.MCP,
        re.compile(r"\bMCP\b|mcp__|\bmcp server", re.I),
        "relies on MCP tools; ARK sessions have none",
    ),
    (
        FlagCode.SUBAGENTS,
        re.compile(
            r"sub-?agents?\b|Task tool|background agent|dispatch (?:a|an|the) \w*\s?agent", re.I
        ),
        "relies on subagents; ARK has one model per session and no model-to-model handoffs",
    ),
    (
        FlagCode.SLASH_COMMAND,
        re.compile(r"(?:^|[\s`(])/(?:setup|run|init)-[a-z0-9-]+"),
        "relies on a slash command ARK lacks",
    ),
    (
        FlagCode.PLUGIN_FILES,
        re.compile(r"\$\{CLAUDE_PLUGIN_ROOT\}|\$ARGUMENTS"),
        "relies on plugin files or arguments ARK does not supply",
    ),
    (
        FlagCode.NEW_PACKAGES,
        re.compile(
            r"\b(?:pip install|uv add|npm (?:i|install)|pnpm add|yarn add|brew install|"
            r"pipx install|uv tool install|cargo install)\b"
        ),
        "suggests installing packages; ARK projects add none without the user's approval",
    ),
    (
        FlagCode.SUPPRESSIONS,
        re.compile(r"#\s*noqa|pyright:\s*ignore|type:\s*ignore|eslint-disable"),
        "teaches suppression comments; ARK's verifier rejects new ones",
    ),
    (
        FlagCode.GIT_COMMANDS,
        re.compile(r"\bgit (?:diff|commit|push|checkout|reset|log|add)\b|\bgh (?:pr|repo|issue)\b"),
        "uses git/gh; ARK sessions have neither, ARK owns Git",
    ),
    (
        FlagCode.HOST_PATHS,
        re.compile(r"~/\.claude|~/\.codex|~/Documents|%USERPROFILE%|C:\\\\Users"),
        "reads or writes host paths; sessions only see the sandbox",
    ),
)
_NETWORK_BY_SUFFIX: tuple[tuple[tuple[str, ...], re.Pattern[str]], ...] = (
    (
        (".py",),
        re.compile(
            r"^\s*(?:import|from)\s+(?:requests|httpx|aiohttp|socket|urllib3)\b"
            r"|urllib\.request|urlopen\(|http\.client",
            re.M,
        ),
    ),
    (
        (".js", ".mjs", ".cjs", ".ts"),
        re.compile(r"\bfetch\(|XMLHttpRequest|require\(['\"]https?['\"]\)|axios"),
    ),
    ((".sh", ".ps1"), re.compile(r"\bcurl\s|\bwget\s|Invoke-WebRequest|Invoke-RestMethod")),
)
_COPYLEFT_RE = re.compile(
    r"\b(?:A|L)?GPL(?:-?[23](?:\.0)?)?\b|GNU (?:Affero |Lesser )?General Public License"
)
# Zero-width joiner is legitimate inside emoji sequences; every other invisible
# or direction-changing character is refused.
_HIDDEN_RE = re.compile(
    "[\u200b\u200c\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)


def _find_hidden(text: str) -> str | None:
    found = _HIDDEN_RE.search(text.removeprefix("\ufeff"))
    if found:
        return found.group()
    for i, ch in enumerate(text):
        if ch == "\u200d":
            before = text[i - 1] if i else ""
            after = text[i + 1] if i + 1 < len(text) else ""
            if not (before and after and ord(before) > 0x2000 and ord(after) > 0x2000):
                return ch
    return None


def scan_skill(files: Mapping[str, bytes]) -> tuple[SkillFlag, ...]:
    """Scan a skill's files before import (FR-48, SEC-21).

    Blocking flags stop the import; warnings are shown in the review and kept
    on the card.
    """
    flags: list[SkillFlag] = []
    total = sum(len(d) for d in files.values())
    if len(files) > MAX_SKILL_FILES or total > MAX_SKILL_BYTES:
        flags.append(SkillFlag(FlagCode.TOO_LARGE, ".", f"{len(files)} files, {total} bytes"))
    for path in sorted(files):
        if path.startswith("/") or ".." in path.split("/") or "\\" in path or not path:
            flags.append(SkillFlag(FlagCode.BAD_PATH, path, "unsafe path"))
    if SKILL_FILE not in files:
        flags.append(SkillFlag(FlagCode.NO_SKILL_FILE, SKILL_FILE, "missing"))
        return tuple(flags)

    for path, data in sorted(files.items()):
        if not path.lower().endswith(_TEXT_SUFFIXES) and not _is_text_like(path, data):
            flags.append(SkillFlag(FlagCode.BINARY_FILE, path, "not a text file"))
            continue
        text = data.decode("utf-8", errors="replace")
        hidden = _find_hidden(text)
        if hidden:
            flags.append(
                SkillFlag(FlagCode.HIDDEN_TEXT, path, f"invisible character U+{ord(hidden):04X}")
            )
        name = path.rsplit("/", 1)[-1].upper()
        if (name.startswith(("LICENSE", "COPYING")) or path == SKILL_FILE) and _COPYLEFT_RE.search(
            text
        ):
            if not any(f.code is FlagCode.COPYLEFT for f in flags):
                flags.append(
                    SkillFlag(
                        FlagCode.COPYLEFT,
                        path,
                        "copyleft licence; check before ARK stores and shares it",
                    )
                )
        if path.endswith(_SCRIPT_SUFFIXES):
            if any(path.endswith(sfx) and pat.search(text) for sfx, pat in _NETWORK_BY_SUFFIX):
                flags.append(
                    SkillFlag(
                        FlagCode.NETWORK_SCRIPT,
                        path,
                        "script uses the network; the sandbox has none",
                    )
                )
            continue
        if path.endswith(".md"):
            for code, pattern, detail in _PROSE_CHECKS:
                if pattern.search(text) and not any(f.code is code for f in flags):
                    flags.append(SkillFlag(code, path, detail))

    scripts = [p for p in files if p.endswith(_SCRIPT_SUFFIXES)]
    if scripts:
        flags.append(
            SkillFlag(
                FlagCode.SCRIPTS, ".", f"{len(scripts)} scripts; they run only in the sandbox"
            )
        )

    meta, body = parse_frontmatter(files[SKILL_FILE].decode("utf-8", errors="replace"))
    if (
        not _NAME_RE.match(meta.get("name", "").strip().lower().replace(" ", "-"))
        or not meta.get("description", "").strip()
    ):
        flags.append(
            SkillFlag(FlagCode.BAD_FRONTMATTER, SKILL_FILE, "needs a name and a description")
        )
    if "allowed-tools" in meta or "tools" in meta:
        flags.append(
            SkillFlag(
                FlagCode.TOOL_GRANT, SKILL_FILE, "declares tools for itself; ARK ignores that"
            )
        )
    if meta.get("disable-model-invocation", "").strip().lower() == "true":
        flags.append(
            SkillFlag(
                FlagCode.USER_ONLY,
                SKILL_FILE,
                "written to be started by a user command, not by a model",
            )
        )
    if "mcp" in meta and not any(f.code is FlagCode.MCP for f in flags):
        flags.append(SkillFlag(FlagCode.MCP, SKILL_FILE, "declares an MCP server"))
    if estimate_tokens(body) > SKILL_TOKENS_MAX:
        flags.append(
            SkillFlag(
                FlagCode.OVERSIZE,
                SKILL_FILE,
                f"about {estimate_tokens(body)} tokens; only on-demand loading, trimmed",
            )
        )
    return tuple(flags)


def _is_text_like(path: str, data: bytes) -> bool:
    name = path.rsplit("/", 1)[-1]
    if name.startswith(".") or "." not in name or name.upper().startswith(("LICENSE", "NOTICE")):
        return b"\0" not in data[:8192]
    return False


# ---------------------------------------------------------------- cards and modes


class SkillOrigin(StrEnum):
    BUILTIN = "builtin"
    PACK = "pack"
    IMPORTED = "imported"


@dataclass(frozen=True)
class SkillCard:
    """ARK's record of an approved skill (ADR-022). Editing it never changes the hash."""

    name: str
    content_hash: str
    summary: str
    stages: tuple[Stage, ...]
    stacks: tuple[str, ...] = (ANY_STACK,)
    warnings: tuple[str, ...] = ()
    origin: SkillOrigin = SkillOrigin.IMPORTED
    source: str = ""

    def __post_init__(self) -> None:
        if not _NAME_RE.match(self.name):
            raise ValueError(f"invalid skill name: {self.name!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", self.content_hash):
            raise ValueError("content_hash must be a sha256 hex digest")
        if not self.summary.strip() or "\n" in self.summary:
            raise ValueError("a card needs a one-line summary")
        if not self.stages:
            raise ValueError("a card needs at least one stage")
        if not self.stacks:
            raise ValueError("a card needs at least one stack")
        object.__setattr__(self, "stages", tuple(self.stages))
        object.__setattr__(self, "stacks", tuple(self.stacks))
        object.__setattr__(self, "warnings", tuple(self.warnings))

    def fits(self, stage: Stage, stack: str) -> bool:
        return stage in self.stages and (ANY_STACK in self.stacks or stack in self.stacks)


class SkillMode(StrEnum):
    OFF = "off"
    ON = "on"
    REQUIRED = "required"


@dataclass(frozen=True)
class SkillSetting:
    """The user's choice for one skill at one stage, for one project or (None) all."""

    name: str
    stage: Stage
    mode: SkillMode
    project: str | None = None


def mode_for(settings: Sequence[SkillSetting], name: str, stage: Stage, project: str) -> SkillMode:
    """A project's own setting wins over the library default; default is OFF (FR-49)."""
    chosen = SkillMode.OFF
    for s in settings:
        if s.name == name and s.stage is stage and s.project is None:
            chosen = s.mode
    for s in settings:
        if s.name == name and s.stage is stage and s.project == project:
            chosen = s.mode
    return chosen


@dataclass(frozen=True)
class Eligible:
    card: SkillCard
    required: bool


def eligible_skills(
    cards: Sequence[SkillCard],
    settings: Sequence[SkillSetting],
    *,
    project: str,
    stage: Stage,
    stack: str,
) -> tuple[Eligible, ...]:
    """Skills a session at `stage` in `project` may be given, by name (ADR-022 rule 2)."""
    out: list[Eligible] = []
    for card in sorted(cards, key=lambda c: c.name):
        if not card.fits(stage, stack):
            continue
        mode = mode_for(settings, card.name, stage, project)
        if mode is not SkillMode.OFF:
            out.append(Eligible(card, required=mode is SkillMode.REQUIRED))
    return tuple(out)


# ---------------------------------------------------------------- assignment


class SkillAssignmentError(ValueError):
    """The lead's picks break a rule; the plan is sent back (ADR-022 rule 3)."""


@dataclass(frozen=True)
class SkillPick:
    name: str
    reason: str


@dataclass(frozen=True)
class SkillAssignment:
    """Skills for one session: `full` load at start, `on_demand` are listed only."""

    full: tuple[str, ...] = ()
    on_demand: tuple[str, ...] = ()
    reasons: Mapping[str, str] = field(default_factory=lambda: {})

    @property
    def names(self) -> tuple[str, ...]:
        return (*self.full, *self.on_demand)


def assign_skills(
    picks: Sequence[SkillPick],
    eligible: Sequence[Eligible],
    *,
    tiny: bool,
    tokens: Mapping[str, int] | None = None,
) -> SkillAssignment:
    """Check the lead's ranked picks and split them into full and on-demand.

    - Required skills are always assigned, first, also to tiny tasks.
    - A tiny task otherwise gets no skills; picks for it are refused.
    - Otherwise 5-7 skills, or all eligible if fewer than 5 are eligible.
    - The first `MAX_FULL` in rank order load in full, if each fits
      `SKILL_TOKENS_MAX` (`tokens` gives their size); the rest are on demand,
      in name order so the listing is stable for the prompt cache.
    """
    by_name = {e.card.name: e for e in eligible}
    required = [e.card.name for e in eligible if e.required]
    seen: set[str] = set(required)
    ranked: list[str] = list(required)
    reasons: dict[str, str] = {n: "required by the user" for n in required}
    for pick in picks:
        if pick.name not in by_name:
            raise SkillAssignmentError(f"{pick.name!r} is not enabled for this stage and project")
        if not pick.reason.strip():
            raise SkillAssignmentError(f"{pick.name!r} needs a reason")
        if pick.name in seen:
            continue
        seen.add(pick.name)
        ranked.append(pick.name)
        reasons[pick.name] = pick.reason.strip()
    if tiny and len(ranked) > len(required):
        raise SkillAssignmentError("tiny tasks get no skills beyond the required ones")
    if not tiny:
        floor = min(MIN_ASSIGNED, len(eligible))
        if not floor <= len(ranked) <= MAX_ASSIGNED:
            raise SkillAssignmentError(
                f"assign {floor}-{MAX_ASSIGNED} skills (required ones included), not {len(ranked)}"
            )
    elif len(ranked) > MAX_ASSIGNED:
        raise SkillAssignmentError(f"more than {MAX_ASSIGNED} required skills")
    sizes = tokens or {}
    full: list[str] = []
    for name in ranked:
        if len(full) < MAX_FULL and sizes.get(name, 0) <= SKILL_TOKENS_MAX:
            full.append(name)
    on_demand = sorted(n for n in ranked if n not in full)
    return SkillAssignment(tuple(full), tuple(on_demand), reasons)


__all__ = [
    "ANY_STACK",
    "BLOCKING_FLAGS",
    "MAX_ASSIGNED",
    "MAX_FULL",
    "MIN_ASSIGNED",
    "PROMPT_TOKEN_CAP",
    "SKILL_FILE",
    "SKILL_TOKENS_MAX",
    "Eligible",
    "FlagCode",
    "SkillAssignment",
    "SkillAssignmentError",
    "SkillCard",
    "SkillFlag",
    "SkillMode",
    "SkillOrigin",
    "SkillPick",
    "SkillSetting",
    "assign_skills",
    "eligible_skills",
    "estimate_tokens",
    "mode_for",
    "parse_frontmatter",
    "scan_skill",
    "skill_hash",
]
