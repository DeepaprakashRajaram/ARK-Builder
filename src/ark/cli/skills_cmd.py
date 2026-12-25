"""`ark skills`: review, import, install bundled skills, list and enable (S4.1, FR-47 to FR-49)."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ark.app.skills import ImportRefused, approve_import, review_skill
from ark.cli.bootstrap import skill_folder_files, skill_library
from ark.domain.ports import SkillLibrary
from ark.domain.skills import SkillMode, SkillOrigin, SkillSetting, mode_for
from ark.domain.values import Stage

REPO_ROOT = Path(__file__).resolve().parents[3]
BUILTIN_DIR = REPO_ROOT / "skills" / "builtin"
PACKS_DIR = REPO_ROOT / "packs"


def add_parser(sub: Any) -> None:
    sk = sub.add_parser("skills", help="Review, import and enable skills")
    sk.add_argument("--library", type=Path, default=None, help="skill library folder")
    act = sk.add_subparsers(dest="action", required=True)

    rv = act.add_parser("review", help="Show a skill folder in full with its findings")
    rv.add_argument("folder", type=Path)

    im = act.add_parser("import", help="Import one reviewed skill (needs --approve)")
    im.add_argument("folder", type=Path)
    im.add_argument("--name", required=True)
    im.add_argument("--summary", required=True)
    im.add_argument(
        "--stages", required=True, help="comma list: research,spec,design,plan,tests,build"
    )
    im.add_argument("--stacks", default="any", help="comma list of pack ids, or any")
    im.add_argument("--approve", action="store_true", help="I have read the review and approve it")

    batch = act.add_parser(
        "import-batch", help="Import skills listed in a cards file (needs --approve)"
    )
    batch.add_argument("cards", type=Path)
    batch.add_argument("--inbox", type=Path, required=True)
    batch.add_argument("--approve", action="store_true")

    act.add_parser("install-bundled", help="Install ARK's built-in and pack skills")

    ls = act.add_parser("list", help="List approved skills and their modes")
    ls.add_argument("--project", default="")

    st = act.add_parser("set", help="Set a skill's mode for a stage")
    st.add_argument("name")
    st.add_argument("stage", choices=[s.value for s in Stage])
    st.add_argument("mode", choices=[m.value for m in SkillMode])
    st.add_argument("--project", default=None, help="one project; default is every project")


def run(args: argparse.Namespace) -> int:
    library = skill_library(args.library)
    action: str = args.action
    if action == "review":
        review = review_skill(skill_folder_files(args.folder))
        print(review.render())
        return 1 if review.blocked else 0
    if action == "import":
        return _import_one(
            library,
            args.folder,
            args.name,
            args.summary,
            _split(args.stages),
            _split(args.stacks),
            approved=bool(args.approve),
            origin=SkillOrigin.IMPORTED,
            source=str(args.folder),
        )
    if action == "import-batch":
        return _import_cards(library, args.cards, args.inbox, approved=bool(args.approve))
    if action == "install-bundled":
        return install_bundled(library)
    if action == "list":
        return _list(library, args.project)
    if action == "set":
        library.set_mode(
            SkillSetting(args.name, Stage(args.stage), SkillMode(args.mode), args.project)
        )
        print(f"{args.name}: {args.stage} = {args.mode} for {args.project or 'every project'}")
        return 0
    return 1


def install_bundled(library: SkillLibrary) -> int:
    """Install ARK's built-in and pack skills; they ship with ARK, so they count as approved.

    Each starts switched on for its stages unless the user already chose a
    library-wide mode; imported skills start off (FR-49).
    """
    status = _import_cards(
        library, BUILTIN_DIR / "cards.json", BUILTIN_DIR, approved=True, origin=SkillOrigin.BUILTIN
    )
    for cards in sorted(PACKS_DIR.glob("*/skills/cards.json")):
        status |= _import_cards(
            library, cards, cards.parent, approved=True, origin=SkillOrigin.PACK
        )
    chosen = {(s.name, s.stage) for s in library.settings() if s.project is None}
    for card in library.cards():
        if card.origin is SkillOrigin.IMPORTED:
            continue
        for stage in card.stages:
            if (card.name, stage) not in chosen:
                library.set_mode(SkillSetting(card.name, stage, SkillMode.ON))
    return status


def _split(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _import_one(
    library: SkillLibrary,
    folder: Path,
    name: str,
    summary: str,
    stages: Sequence[str],
    stacks: Sequence[str],
    *,
    approved: bool,
    origin: SkillOrigin,
    source: str,
) -> int:
    review = review_skill(skill_folder_files(folder))
    try:
        card = approve_import(
            library,
            review,
            approved=approved,
            name=name,
            summary=summary,
            stages=[Stage(s) for s in stages],
            stacks=stacks,
            origin=origin,
            source=source,
        )
    except ImportRefused as exc:
        print(f"{name}: not imported: {exc}")
        return 1
    note = f", {len(card.warnings)} warnings" if card.warnings else ""
    print(f"{name}: imported ({card.content_hash[:12]}{note})")
    return 0


def _import_cards(
    library: SkillLibrary,
    cards_file: Path,
    inbox: Path,
    *,
    approved: bool,
    origin: SkillOrigin = SkillOrigin.IMPORTED,
) -> int:
    entries: list[dict[str, Any]] = json.loads(cards_file.read_text(encoding="utf-8"))
    status = 0
    for entry in entries:
        folder = inbox / str(entry["dir"])
        status |= _import_one(
            library,
            folder,
            str(entry.get("name") or entry["dir"]),
            str(entry["summary"]),
            [str(s) for s in entry["stages"]],
            [str(s) for s in entry.get("stacks", ["any"])],
            approved=approved,
            origin=origin,
            source=str(entry.get("source", folder)),
        )
    return status


def _list(library: SkillLibrary, project: str) -> int:
    settings = library.settings()
    for card in sorted(library.cards(), key=lambda c: c.name):
        modes = ", ".join(
            f"{st.value}={mode_for(settings, card.name, st, project).value}" for st in card.stages
        )
        print(f"{card.name} [{card.origin.value}; {'/'.join(card.stacks)}] {card.summary}")
        print(f"    {modes}" + (f"; {len(card.warnings)} warnings" if card.warnings else ""))
    return 0
