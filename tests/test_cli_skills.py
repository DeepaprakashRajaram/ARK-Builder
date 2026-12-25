"""`ark skills` commands and the bundled skills shipped with ARK (S4.1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ark.adapters.skill_library import FileSkillLibrary, read_skill_folder
from ark.cli import main
from ark.cli.skills_cmd import BUILTIN_DIR, PACKS_DIR
from ark.domain.skills import SkillMode, SkillOrigin, mode_for, parse_frontmatter, scan_skill
from ark.domain.values import Stage

SKILL = "---\nname: demo\ndescription: Demo.\n---\nDo the thing.\n"


def _folder(tmp_path: Path, body: str = SKILL, name: str = "demo") -> Path:
    folder = tmp_path / "inbox" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(body, encoding="utf-8")
    return folder


def _run(lib: Path, *args: str) -> int:
    return main(["skills", "--library", str(lib), *args])


def test_review_prints_everything_and_fails_on_blocking_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path / "lib", "review", str(_folder(tmp_path))) == 0
    assert "===== SKILL.md" in capsys.readouterr().out
    bad = _folder(tmp_path, SKILL.replace("thing", "th\u202eing"), name="bad")
    assert _run(tmp_path / "lib", "review", str(bad)) == 1
    assert "BLOCKED: hidden_text" in capsys.readouterr().out


def test_import_needs_approve(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lib = tmp_path / "lib"
    folder = str(_folder(tmp_path))
    common = ["--name", "demo", "--summary", "A demo.", "--stages", "build,tests"]
    assert _run(lib, "import", folder, *common) == 1
    assert "not approved" in capsys.readouterr().out
    assert FileSkillLibrary(lib).cards() == []
    assert _run(lib, "import", folder, *common, "--approve") == 0
    (card,) = FileSkillLibrary(lib).cards()
    assert card.stages == (Stage.BUILD, Stage.TESTS) and card.origin is SkillOrigin.IMPORTED
    # Imported skills start off (FR-49).
    assert mode_for(FileSkillLibrary(lib).settings(), "demo", Stage.BUILD, "p") is SkillMode.OFF


def test_import_batch_and_set_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lib = tmp_path / "lib"
    _folder(tmp_path)
    cards = tmp_path / "cards.json"
    cards.write_text(json.dumps([{"dir": "demo", "summary": "A demo.", "stages": ["build"]}]))
    assert _run(lib, "import-batch", str(cards), "--inbox", str(tmp_path / "inbox")) == 1
    assert (
        _run(lib, "import-batch", str(cards), "--inbox", str(tmp_path / "inbox"), "--approve") == 0
    )
    assert _run(lib, "set", "demo", "build", "required", "--project", "p1") == 0
    capsys.readouterr()
    assert _run(lib, "list", "--project", "p1") == 0
    assert "build=required" in capsys.readouterr().out


def test_install_bundled_installs_every_bundled_skill_switched_on(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    assert _run(lib, "install-bundled") == 0
    library = FileSkillLibrary(lib)
    cards = {c.name: c for c in library.cards()}
    assert {
        "plan-tasks",
        "write-acceptance-tests",
        "review-failure",
        "python-strict-typing",
    } <= set(cards)
    assert cards["python-strict-typing"].origin is SkillOrigin.PACK
    assert cards["plan-tasks"].origin is SkillOrigin.BUILTIN
    for card in cards.values():
        for stage in card.stages:
            assert mode_for(library.settings(), card.name, stage, "any") is SkillMode.ON
    # A user's choice survives reinstalling.
    assert _run(lib, "set", "plan-tasks", "plan", "off") == 0
    assert _run(lib, "install-bundled") == 0
    assert (
        mode_for(FileSkillLibrary(lib).settings(), "plan-tasks", Stage.PLAN, "p") is SkillMode.OFF
    )


def _bundled() -> list[tuple[Path, dict[str, object]]]:
    out: list[tuple[Path, dict[str, object]]] = []
    for cards in (BUILTIN_DIR / "cards.json", *sorted(PACKS_DIR.glob("*/skills/cards.json"))):
        for entry in json.loads(cards.read_text(encoding="utf-8")):
            out.append((cards.parent / str(entry["dir"]), entry))
    return out


def test_bundled_skills_are_clean_and_match_their_cards() -> None:
    bundled = _bundled()
    assert len(bundled) >= 8
    folders = {p for p, _ in bundled}
    on_disk = {p for p in BUILTIN_DIR.iterdir() if p.is_dir()} | {
        p for p in PACKS_DIR.glob("*/skills/*") if p.is_dir()
    }
    assert folders == on_disk, "every bundled skill folder needs a card, and every card a folder"
    for folder, entry in bundled:
        files = read_skill_folder(folder)
        assert scan_skill(files) == (), f"{folder.name} has findings"
        meta, body = parse_frontmatter(files["SKILL.md"].decode("utf-8"))
        assert meta["name"] == entry["dir"]
        assert len(body.split()) < 1500, f"{folder.name} is too long to load in full"
        assert all(Stage(s) for s in entry["stages"])  # type: ignore[union-attr]
