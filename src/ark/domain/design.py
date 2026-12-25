"""The design: options compared on fixed points, the chosen design, boundary rules (S4.3).

PRD FR-45 and FR-46; ARCHITECTURE §5.2; ADR-016. Pure functions.

The structure check is code, not a model (ARCHITECTURE §5.2). It confirms:

- every criterion appears in every option's comparison (the model names the
  criteria an option does not meet; ARK lists all of them);
- exactly one option is marked as the simplest that could work;
- the recommendation meets every criterion;
- every link (package sources, rejected choices, dependency risk) comes from
  the research brief, so a claim traces to dated research;
- the language is one a stack pack covers;
- module boundary rules are well formed, so the verifier can enforce them;
- every driver cites the criteria it comes from (`C3`), and only real ones.

It cannot judge whether the reasoning is good; the design-trap fixtures
measure that.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .intake import as_list, as_object, text_problem
from .research import normalize_link

MAX_OPTIONS = 3
MAX_TEXT = 1_500
#: Longer limits where a careful design needs room (error handling, decision records).
MAX_LONG_TEXT = 4_000
MAX_DECISION_TEXT = 2_500
_MODULE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_CRITERION_ID = re.compile(r"(?<![\w])C\d+(?![\w])")
_PACKAGE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_DIAGRAM_START = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram",
    "erDiagram",
)
POINTS = ("simplicity", "testability", "dependency_risk", "cost_of_change")


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    source: str  # a research link, or "" when research was skipped


@dataclass(frozen=True)
class Fit:
    criterion: str
    meets: bool
    how: str


@dataclass(frozen=True)
class Option:
    name: str
    summary: str
    simplest: bool
    fit: tuple[Fit, ...]
    points: Mapping[str, str]  # POINTS -> reason
    packages: tuple[Package, ...] = ()
    links: tuple[str, ...] = ()

    def meets_all(self) -> bool:
        return all(f.meets for f in self.fit)


@dataclass(frozen=True)
class ModuleRule:
    """A module of the chosen design: the Python package it owns and what it may import."""

    name: str
    package: str
    owns: str
    may_import: tuple[str, ...] = ()


@dataclass(frozen=True)
class BoundaryRules:
    """Module boundaries the verifier enforces on every task (FR-46)."""

    modules: tuple[ModuleRule, ...]

    def owner(self, dotted: str) -> ModuleRule | None:
        """The module whose package is the longest prefix of `dotted`."""
        best: ModuleRule | None = None
        for m in self.modules:
            if (dotted == m.package or dotted.startswith(m.package + ".")) and (
                best is None or len(m.package) > len(best.package)
            ):
                best = m
        return best

    def to_json(self) -> str:
        return json.dumps(
            [
                {
                    "name": m.name,
                    "package": m.package,
                    "owns": m.owns,
                    "may_import": list(m.may_import),
                }
                for m in self.modules
            ]
        )

    @staticmethod
    def from_json(raw: str) -> BoundaryRules:
        items = as_list(json.loads(raw)) or []
        modules: list[ModuleRule] = []
        for item in items:
            entry = as_object(item) or {}
            may = as_list(entry.get("may_import")) or []
            modules.append(
                ModuleRule(
                    str(entry["name"]),
                    str(entry["package"]),
                    str(entry.get("owns", "")),
                    tuple(str(x) for x in may),
                )
            )
        return BoundaryRules(tuple(modules))


@dataclass(frozen=True)
class Decision:
    title: str
    context: str
    decision: str
    alternatives: str
    consequences: str


@dataclass(frozen=True)
class Rejected:
    name: str
    why: str
    source: str


@dataclass(frozen=True)
class AcceptedRisk:
    """A package risk the design keeps on purpose, with the reason (shown at the gate)."""

    package: str
    reason: str


@dataclass(frozen=True)
class Design:
    drivers: tuple[str, ...]
    options: tuple[Option, ...]
    recommended: str
    why: str
    would_change: str
    language: str
    boundaries: BoundaryRules
    interfaces: tuple[str, ...]
    data_and_errors: str
    diagrams: tuple[str, ...]
    decisions: tuple[Decision, ...]
    rejected: tuple[Rejected, ...] = field(default=())
    accepted_risks: tuple[AcceptedRisk, ...] = field(default=())

    def chosen(self) -> Option:
        return next(o for o in self.options if o.name == self.recommended)


@dataclass(frozen=True)
class DesignCheck:
    design: Design | None
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.design is not None and not self.problems


def _text(value: object, limit: int = MAX_TEXT) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        return None
    return value.strip()


def _need(value: object, label: str, problems: list[str], limit: int = MAX_TEXT) -> str | None:
    """Required text: None, with the exact problem recorded, if it is not acceptable."""
    why = text_problem(value, limit)
    if why or not isinstance(value, str):
        problems.append(f"{label} {why or 'must be text'}")
        return None
    return value.strip()


def _optional(value: object, label: str, problems: list[str], limit: int = MAX_TEXT) -> str:
    """Optional text: "" when absent; a problem only when present and not acceptable."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    return _need(value, label, problems, limit) or ""


def _strings(value: object) -> tuple[str, ...]:
    return tuple(s.strip() for s in as_list(value) or [] if isinstance(s, str) and s.strip())


def check_design(
    raw: Mapping[str, object],
    *,
    criteria: Sequence[str],
    research_links: Iterable[str] | None,
    languages: Sequence[str],
) -> DesignCheck:
    """Check a submitted design against FR-45 and FR-46.

    `research_links` are the research brief's sources (and the user's file
    links); None means research was skipped, so packages may carry no source.
    """
    problems: list[str] = []
    research = None if research_links is None else {normalize_link(u) for u in research_links}

    def linked(url: str, where: str) -> None:
        if research is None:
            problems.append(f"{where}: research was skipped, so no link can be cited")
        elif normalize_link(url) not in research:
            problems.append(f"{where}: {url[:100]!r} is not in the research brief")

    drivers = _strings(raw.get("drivers"))
    if not drivers:
        problems.append("`drivers` is missing: list what shapes the design")
    for n, driver in enumerate(drivers, start=1):
        cited = cited_criteria(driver)
        unknown_ids = [c for c in cited if c not in criteria]
        if not cited:
            problems.append(f"driver {n} cites no criterion: name the ids it comes from, like (C2)")
        elif unknown_ids:
            problems.append(f"driver {n} cites criteria the spec does not have: {unknown_ids}")
    options: list[Option] = []
    raw_options = as_list(raw.get("options")) or []
    if not 1 <= len(raw_options) <= MAX_OPTIONS:
        problems.append(f"give 1 to {MAX_OPTIONS} options, not {len(raw_options)}")
    for i, item in enumerate(raw_options[:MAX_OPTIONS], start=1):
        option = _option(as_object(item), i, criteria, problems, linked, research is None)
        if option is not None:
            options.append(option)
    names = [o.name for o in options]
    if len(set(names)) != len(names):
        problems.append("option names must be unique")
    simplest = [o for o in options if o.simplest]
    if len(simplest) != 1:
        problems.append("mark exactly one option as the simplest that could work (`simplest`)")
    rejected: list[Rejected] = []
    for i, item in enumerate(as_list(raw.get("rejected", [])) or [], start=1):
        entry = as_object(item) or {}
        name = _need(entry.get("name"), f"rejected {i}: `name`", problems, 200)
        why = _need(entry.get("why"), f"rejected {i}: `why`", problems)
        source = entry.get("source")
        if name is None or why is None:
            continue
        src = source.strip() if isinstance(source, str) else ""
        if src:
            linked(src, f"rejected {name}")
        rejected.append(Rejected(name, why, src))
    if len(raw_options) == 1 and not rejected:
        problems.append("with a single option, list the rejected alternatives in `rejected`")
    recommendation = as_object(raw.get("recommendation")) or {}
    recommended = _text(recommendation.get("option"), 200) or ""
    why = _need(recommendation.get("why"), "`recommendation.why`", problems) or ""
    would_change = (
        _need(recommendation.get("would_change"), "`recommendation.would_change`", problems) or ""
    )
    chosen = next((o for o in options if o.name == recommended), None)
    if chosen is None:
        problems.append("`recommendation.option` must name one of the options")
    elif not chosen.meets_all():
        problems.append(f"the recommended option {recommended!r} does not meet every criterion")
    language = str(raw.get("language", "")).strip().lower()
    if language not in languages:
        problems.append(f"`language` must be one ARK can verify: {', '.join(languages)}")
    boundaries = _boundaries(raw.get("modules"), problems)
    interfaces = _strings(raw.get("interfaces"))
    if not interfaces:
        problems.append("`interfaces` is empty: list the public interfaces modules use")
    data_and_errors = (
        _need(raw.get("data_and_errors"), "`data_and_errors`", problems, MAX_LONG_TEXT) or ""
    )
    diagrams = _strings(raw.get("diagrams"))
    if len(diagrams) < 2 or not all(d.startswith(_DIAGRAM_START) for d in diagrams):
        problems.append(
            "`diagrams` needs two Mermaid diagrams (flowchart, graph, …): the modules and the "
            "main flow"
        )
    unnamed = [m.name for m in boundaries.modules if not any(_names(d, m.name) for d in diagrams)]
    if diagrams and unnamed:
        problems.append(f"no diagram shows the modules {unnamed}")
    imported = {name for m in boundaries.modules for name in m.may_import}
    no_interface = [
        m.name
        for m in boundaries.modules
        if m.name in imported and not any(_names(i, m.name) or m.package in i for i in interfaces)
    ]
    if no_interface:
        problems.append(
            f"`interfaces` lists nothing for {no_interface}, which other modules import; "
            "give their public functions and types"
        )
    decisions: list[Decision] = []
    for i, item in enumerate(as_list(raw.get("decisions", [])) or [], start=1):
        entry = as_object(item) or {}
        values = [
            _need(
                entry.get(k),
                f"decision {i}: `{k}`",
                problems,
                200 if k == "title" else MAX_DECISION_TEXT,
            )
            for k in ("title", "context", "decision", "alternatives", "consequences")
        ]
        if any(v is None for v in values):
            continue
        decisions.append(Decision(*(v or "" for v in values)))
    if not decisions:
        problems.append(
            "`decisions` is empty: record at least the choice that is costliest to undo"
        )
    accepted: list[AcceptedRisk] = []
    chosen_packages: set[str] = {p.name.lower() for p in chosen.packages} if chosen else set()
    for i, item in enumerate(as_list(raw.get("accepted_risks", [])) or [], start=1):
        entry = as_object(item) or {}
        package = _need(entry.get("package"), f"accepted risk {i}: `package`", problems, 100)
        reason = _need(entry.get("reason"), f"accepted risk {i}: `reason`", problems)
        if package is None or reason is None:
            pass
        elif package.lower() not in chosen_packages:
            problems.append(
                f"accepted risk {i}: {package!r} is not a package of the recommended option"
            )
        else:
            accepted.append(AcceptedRisk(package, reason))
    if problems or chosen is None:
        return DesignCheck(None, tuple(dict.fromkeys(problems)))
    design = Design(
        drivers=drivers,
        options=tuple(options),
        recommended=recommended,
        why=why,
        would_change=would_change,
        language=language,
        boundaries=boundaries,
        interfaces=interfaces,
        data_and_errors=data_and_errors,
        diagrams=diagrams,
        decisions=tuple(decisions),
        rejected=tuple(rejected),
        accepted_risks=tuple(accepted),
    )
    return DesignCheck(design, ())


def cited_criteria(text: str) -> tuple[str, ...]:
    """Criterion ids (`C3`) mentioned in `text`, in order, once each."""
    return tuple(dict.fromkeys(_CRITERION_ID.findall(text)))


def _names(text: str, name: str) -> bool:
    """True if `text` mentions the module `name` as a word."""
    return re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", text) is not None


def _option(
    entry: dict[str, object] | None,
    i: int,
    criteria: Sequence[str],
    problems: list[str],
    linked: Callable[[str, str], None],
    research_skipped: bool,
) -> Option | None:
    if entry is None:
        problems.append(f"option {i} is not an object")
        return None
    name = _need(entry.get("name"), f"option {i}: `name`", problems, 200)
    summary = _need(entry.get("summary"), f"option {i}: `summary`", problems)
    if name is None or summary is None:
        return None
    unmet_raw = as_list(entry.get("unmet", []))
    if unmet_raw is None or not all(isinstance(c, str) for c in unmet_raw):
        problems.append(f"{name}: `unmet` must be a list of criterion ids")
        unmet_raw = []
    unknown = [str(c) for c in unmet_raw if c not in criteria]
    if unknown:
        problems.append(f"{name}: `unmet` names unknown criteria {unknown}")
    unmet = {str(c) for c in unmet_raw}
    notes = _optional(entry.get("fit_notes"), f"{name}: `fit_notes`", problems)
    if unmet and not notes:
        problems.append(f"{name}: `fit_notes` must say why {', '.join(sorted(unmet))} are not met")
    # Every criterion appears in the comparison: ARK lists each one as met or
    # not met, so the model only names the exceptions (FR-45).
    fits = [Fit(c, c not in unmet, notes) for c in criteria]
    points: dict[str, str] = {}
    for point in POINTS:
        reason = _need(entry.get(point), f"{name}: `{point}`", problems)
        if reason is not None:
            points[point] = reason
    packages: list[Package] = []
    for item in as_list(entry.get("packages", [])) or []:
        p = as_object(item) or {}
        pname = _need(p.get("name"), f"{name}: a package's `name`", problems, 100)
        if pname is None:
            continue
        source = p.get("source")
        src = source.strip() if isinstance(source, str) else ""
        if src:
            linked(src, f"{name}: package {pname}")
        elif not src and not research_skipped:
            problems.append(
                f"{name}: package {pname} needs a `source` link from the research brief"
            )
        version = p.get("version")
        packages.append(Package(pname, version.strip() if isinstance(version, str) else "", src))
    links = _strings(entry.get("links"))
    for url in links:
        linked(url, f"{name}: link")
    return Option(
        name, summary, entry.get("simplest") is True, tuple(fits), points, tuple(packages), links
    )


def _boundaries(value: object, problems: list[str]) -> BoundaryRules:
    modules: list[ModuleRule] = []
    for i, item in enumerate(as_list(value) or [], start=1):
        entry = as_object(item) or {}
        name, package = entry.get("name"), entry.get("package")
        if not isinstance(name, str) or not _MODULE_NAME.fullmatch(name):
            problems.append(f"module {i}: `name` must be lower-case, like `core`")
            continue
        if not isinstance(package, str) or not _PACKAGE.fullmatch(package):
            problems.append(f"module {name}: `package` must be a dotted Python package")
            continue
        owns = _need(
            entry.get("owns"), f"module {name}: `owns` (what it is responsible for)", problems
        )
        if owns is None:
            continue
        may = tuple(str(x) for x in as_list(entry.get("may_import", [])) or [])
        modules.append(ModuleRule(name, package, owns, may))
    if not modules:
        problems.append("`modules` is empty: the design needs at least one module")
    names = {m.name for m in modules}
    packages = [m.package for m in modules]
    if len(names) != len(modules) or len(set(packages)) != len(packages):
        problems.append("module names and packages must be unique")
    for m in modules:
        unknown = [x for x in m.may_import if x not in names]
        if unknown:
            problems.append(f"module {m.name}: may_import names unknown modules {unknown}")
        if m.name in m.may_import:
            problems.append(f"module {m.name}: may_import lists itself")
    return BoundaryRules(tuple(modules))


# ------------------------------------------------------------------ storing and showing


def design_to_json(raw: Mapping[str, object]) -> str:
    """The submission as ARK stores it (it passed `check_design`)."""
    return json.dumps(dict(raw), ensure_ascii=False)


def render_architecture(design: Design, *, title: str) -> str:
    """`ARCHITECTURE.md`, rendered by ARK (FR-45, FR-46)."""
    lines = [f"# Architecture: {title}", "", "## What shapes the design", ""]
    lines += [f"- {d}" for d in design.drivers]
    cited = {c for d in design.drivers for c in cited_criteria(d)}
    every = [f.criterion for f in design.options[0].fit] if design.options else []
    passive = [c for c in every if c not in cited]
    if passive:
        lines += ["", f"Criteria that do not shape the design: {', '.join(passive)}."]
    lines += ["", "## Options compared", ""]
    for o in design.options:
        tag = " (simplest)" if o.simplest else ""
        lines += [f"### {o.name}{tag}", "", o.summary, ""]
        unmet = [f.criterion for f in o.fit if not f.meets]
        every = f"{o.fit[0].criterion} to {o.fit[-1].criterion}" if o.fit else ""
        verdict = (
            f"meets every criterion ({every})"
            if not unmet
            else f"does not meet {', '.join(unmet)} (dropped)"
        )
        note = o.fit[0].how if o.fit and o.fit[0].how else ""
        lines.append(f"- **Fit:** {verdict}" + (f". {note}" if note else ""))
        for point in POINTS:
            lines.append(f"- **{point.replace('_', ' ').capitalize()}:** {o.points[point]}")
        if o.packages:
            pk = ", ".join(
                f"{p.name} {p.version}".strip() + (f" ({p.source})" if p.source else "")
                for p in o.packages
            )
            lines.append(f"- **Packages:** {pk}")
        lines.append("")
    if design.rejected:
        lines += ["### Rejected", ""]
        lines += [
            f"- {r.name}: {r.why}" + (f" ({r.source})" if r.source else "") for r in design.rejected
        ]
        lines.append("")
    lines += [
        "## Recommendation",
        "",
        f"**{design.recommended}.** {design.why}",
        "",
        f"What would change this: {design.would_change}",
        "",
        *(
            ["Package risks kept on purpose:", ""]
            + [f"- {r.package}: {r.reason}" for r in design.accepted_risks]
            + [""]
            if design.accepted_risks
            else []
        ),
        "## Modules and boundaries",
        "",
        "The verifier enforces these import rules on every task.",
        "",
    ]
    for m in design.boundaries.modules:
        may = ", ".join(f"`{x}`" for x in m.may_import) or "nothing of ours"
        lines.append(f"- **{m.name}** (`{m.package}`): {m.owns} May import: {may}.")
    lines += ["", "## Interfaces", ""]
    lines += [f"- `{i}`" for i in design.interfaces]
    lines += ["", "## Data and errors", "", design.data_and_errors, "", "## Diagrams", ""]
    for d in design.diagrams:
        lines += ["```mermaid", d, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def render_decisions(design: Design) -> dict[str, str]:
    """Short decision records, one document each (FR-46)."""
    out: dict[str, str] = {}
    for n, d in enumerate(design.decisions, start=1):
        slug = re.sub(r"[^a-z0-9]+", "-", d.title.lower()).strip("-")[:40] or "decision"
        out[f"docs/decisions/{n:03d}-{slug}.md"] = (
            f"# {n:03d}: {d.title}\n\n## Context\n{d.context}\n\n## Decision\n{d.decision}\n\n"
            f"## Alternatives\n{d.alternatives}\n\n## Consequences\n{d.consequences}\n"
        )
    return out


__all__ = [
    "POINTS",
    "AcceptedRisk",
    "BoundaryRules",
    "Decision",
    "Design",
    "DesignCheck",
    "Fit",
    "ModuleRule",
    "Option",
    "Package",
    "Rejected",
    "check_design",
    "cited_criteria",
    "design_to_json",
    "render_architecture",
    "render_decisions",
]
