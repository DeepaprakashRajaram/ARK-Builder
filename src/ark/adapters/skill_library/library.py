"""File-backed skill library (S4.1; ARCHITECTURE §7.7, ADR-022, SEC-21).

Layout under `root` (default `%USERPROFILE%\\.ark\\skills`):

    store/<content-hash>/...   the approved files, exactly as reviewed
    cards.json                 one card per skill name
    settings.json              the user's modes per stage and project

Every `load` and `files` call hashes the stored files again; a copy that
changed after approval raises `SkillAltered` and is never returned.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ark.domain.errors import SkillAltered
from ark.domain.skills import (
    MAX_SKILL_BYTES,
    MAX_SKILL_FILES,
    SKILL_FILE,
    SkillCard,
    SkillMode,
    SkillOrigin,
    SkillSetting,
    skill_hash,
)
from ark.domain.values import SkillBody, SkillRef, Stage


class SkillFolderError(ValueError):
    """A folder offered for import cannot be read safely."""


def read_skill_folder(folder: Path) -> dict[str, bytes]:
    """Read every file under `folder` for review; refuse links and oversized folders.

    Paths are relative, `/`-separated. Nothing is executed.
    """
    if folder.is_symlink() or not folder.is_dir():
        raise SkillFolderError(f"{folder} is not a folder")
    files: dict[str, bytes] = {}
    total = 0
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise SkillFolderError(f"{path} is a link; skills may not contain links")
        if not path.is_file():
            continue
        rel = path.relative_to(folder).as_posix()
        data = path.read_bytes()
        total += len(data)
        files[rel] = data
        if len(files) > MAX_SKILL_FILES or total > MAX_SKILL_BYTES:
            raise SkillFolderError(f"{folder} is larger than a skill may be")
    return files


class FileSkillLibrary:
    """`ark.domain.ports.SkillLibrary` on the local filesystem."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._store = root / "store"
        self._store.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ reads

    def cards(self) -> Sequence[SkillCard]:
        return [_card_from(d) for d in self._read_json("cards.json", {}).values()]

    def settings(self) -> Sequence[SkillSetting]:
        return [_setting_from(d) for d in self._read_json("settings.json", [])]

    def load(self, skill: SkillRef) -> SkillBody:
        files = self.files(skill)
        return SkillBody(skill, files[SKILL_FILE].decode("utf-8", errors="replace"))

    def files(self, skill: SkillRef) -> Mapping[str, bytes]:
        card = self._card(skill.name)
        if card is None or card.content_hash != skill.content_hash:
            raise SkillAltered(f"skill {skill.name!r} with that hash is not approved")
        folder = self._store / skill.content_hash
        files: dict[str, bytes] = {}
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_symlink():
                    raise SkillAltered(f"skill {skill.name!r} now contains a link")
                if path.is_file():
                    files[path.relative_to(folder).as_posix()] = path.read_bytes()
        if SKILL_FILE not in files or skill_hash(files) != skill.content_hash:
            raise SkillAltered(f"stored copy of {skill.name!r} changed after approval; not loaded")
        return files

    # ------------------------------------------------------------ writes

    def add(self, files: Mapping[str, bytes], card: SkillCard) -> None:
        if skill_hash(files) != card.content_hash:
            raise ValueError("files do not match the card's content hash")
        target = self._store / card.content_hash
        if not target.exists():
            tmp = Path(tempfile.mkdtemp(prefix=".import-", dir=self._store))
            try:
                for rel, data in files.items():
                    dest = tmp / rel
                    if not dest.resolve().is_relative_to(tmp.resolve()):
                        raise ValueError(f"unsafe path in skill: {rel!r}")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                tmp.rename(target)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
        cards = self._read_json("cards.json", {})
        cards[card.name] = _card_to(card)
        self._write_json("cards.json", cards)

    def set_mode(self, setting: SkillSetting) -> None:
        if self._card(setting.name) is None:
            raise KeyError(f"no approved skill named {setting.name!r}")
        kept = [
            d
            for d in self._read_json("settings.json", [])
            if not (
                d["name"] == setting.name
                and d["stage"] == setting.stage.value
                and d.get("project") == setting.project
            )
        ]
        kept.append(_setting_to(setting))
        self._write_json("settings.json", kept)

    def remove(self, name: str) -> None:
        cards = self._read_json("cards.json", {})
        cards.pop(name, None)
        self._write_json("cards.json", cards)
        settings = [d for d in self._read_json("settings.json", []) if d["name"] != name]
        self._write_json("settings.json", settings)

    # ------------------------------------------------------------ helpers

    def _card(self, name: str) -> SkillCard | None:
        raw = self._read_json("cards.json", {}).get(name)
        return None if raw is None else _card_from(raw)

    def _read_json(self, name: str, default: Any) -> Any:
        path = self._root / name
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, name: str, data: object) -> None:
        path = self._root / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)


def _card_to(card: SkillCard) -> dict[str, Any]:
    return {
        "name": card.name,
        "content_hash": card.content_hash,
        "summary": card.summary,
        "stages": [s.value for s in card.stages],
        "stacks": list(card.stacks),
        "warnings": list(card.warnings),
        "origin": card.origin.value,
        "source": card.source,
    }


def _card_from(d: Mapping[str, Any]) -> SkillCard:
    return SkillCard(
        name=str(d["name"]),
        content_hash=str(d["content_hash"]),
        summary=str(d["summary"]),
        stages=tuple(Stage(s) for s in d["stages"]),
        stacks=tuple(str(s) for s in d["stacks"]),
        warnings=tuple(str(w) for w in d.get("warnings", ())),
        origin=SkillOrigin(d.get("origin", SkillOrigin.IMPORTED.value)),
        source=str(d.get("source", "")),
    )


def _setting_to(s: SkillSetting) -> dict[str, Any]:
    return {"name": s.name, "stage": s.stage.value, "mode": s.mode.value, "project": s.project}


def _setting_from(d: Mapping[str, Any]) -> SkillSetting:
    project = d.get("project")
    return SkillSetting(
        name=str(d["name"]),
        stage=Stage(d["stage"]),
        mode=SkillMode(d["mode"]),
        project=None if project is None else str(project),
    )


__all__ = ["FileSkillLibrary", "SkillFolderError", "read_skill_folder"]
