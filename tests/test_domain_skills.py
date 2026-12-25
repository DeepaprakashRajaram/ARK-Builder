"""Skills domain: hash, frontmatter, import scan, cards, modes and selection (S4.1)."""

from __future__ import annotations

import pytest

from ark.domain.skills import (
    MAX_ASSIGNED,
    SKILL_TOKENS_MAX,
    Eligible,
    FlagCode,
    SkillAssignmentError,
    SkillCard,
    SkillMode,
    SkillOrigin,
    SkillPick,
    SkillSetting,
    assign_skills,
    eligible_skills,
    estimate_tokens,
    mode_for,
    parse_frontmatter,
    scan_skill,
    skill_hash,
)
from ark.domain.values import Stage

HASH = "a" * 64


def _skill(
    body: str = "Do the thing.", meta: str = "name: demo\ndescription: A demo."
) -> dict[str, bytes]:
    return {"SKILL.md": f"---\n{meta}\n---\n{body}\n".encode()}


def _codes(files: dict[str, bytes]) -> set[FlagCode]:
    return {f.code for f in scan_skill(files)}


# ---------------------------------------------------------------- hash and frontmatter


def test_hash_covers_every_path_and_byte_and_ignores_order() -> None:
    a = {"SKILL.md": b"x", "ref/a.md": b"y"}
    assert skill_hash(a) == skill_hash(dict(reversed(list(a.items()))))
    assert skill_hash(a) != skill_hash({**a, "ref/a.md": b"z"})
    assert skill_hash(a) != skill_hash({"SKILL.md": b"x", "ref/b.md": b"y"})
    assert skill_hash(a) != skill_hash({"SKILL.md": b"x"})


def test_frontmatter_handles_quotes_blocks_and_continuations() -> None:
    text = (
        '---\nname: "tdd"\ndescription: >\n  Test first.\n  Then code.\n'
        "allowed-tools: Read, Bash\nmetadata:\n  origin: x\n---\n# Body\n"
    )
    meta, body = parse_frontmatter(text)
    assert meta["name"] == "tdd"
    assert meta["description"] == "Test first. Then code."
    assert meta["allowed-tools"] == "Read, Bash"
    assert body == "# Body"
    assert parse_frontmatter("no frontmatter") == ({}, "no frontmatter")
    assert parse_frontmatter("---\nname: x\n") == ({}, "---\nname: x\n")


# ---------------------------------------------------------------- scan: blocking


def test_clean_skill_has_no_flags() -> None:
    assert scan_skill(_skill()) == ()


@pytest.mark.parametrize(
    ("files", "code"),
    [
        ({"README.md": b"x"}, FlagCode.NO_SKILL_FILE),
        (_skill(meta="name: demo"), FlagCode.BAD_FRONTMATTER),
        (_skill(meta="description: only"), FlagCode.BAD_FRONTMATTER),
        (_skill("Run \u202eevil\u202c here."), FlagCode.HIDDEN_TEXT),
        (_skill("zero\u200bwidth"), FlagCode.HIDDEN_TEXT),
        (_skill("tag \U000e0041 chars"), FlagCode.HIDDEN_TEXT),
        (_skill("stray \u200d joiner"), FlagCode.HIDDEN_TEXT),
        ({**_skill(), "bin/tool.exe": b"MZ\x00\x01"}, FlagCode.BINARY_FILE),
        ({**_skill(), "../escape.md": b"x"}, FlagCode.BAD_PATH),
        ({**_skill(), "/abs.md": b"x"}, FlagCode.BAD_PATH),
    ],
)
def test_blocking_flags(files: dict[str, bytes], code: FlagCode) -> None:
    flags = [f for f in scan_skill(files) if f.code is code]
    assert flags and all(f.blocking for f in flags)


def test_emoji_joiner_and_leading_bom_are_allowed() -> None:
    assert FlagCode.HIDDEN_TEXT not in _codes(_skill("Team: \U0001f468\u200d\U0001f4bb ok"))
    assert scan_skill({"SKILL.md": "\ufeff".encode() + _skill()["SKILL.md"]}) == ()


def test_too_many_files_is_blocked() -> None:
    files = {**_skill(), **{f"ref/{i}.md": b"x" for i in range(400)}}
    assert FlagCode.TOO_LARGE in _codes(files)


# ---------------------------------------------------------------- scan: warnings


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("Use the exa MCP server to search.", FlagCode.MCP),
        ("Dispatch a subagent per task.", FlagCode.SUBAGENTS),
        ("First run /setup-matt-pocock-skills.", FlagCode.SLASH_COMMAND),
        ("Read ${CLAUDE_PLUGIN_ROOT}/x.md", FlagCode.PLUGIN_FILES),
        ("Then pip install pytest-cov.", FlagCode.NEW_PACKAGES),
        ("Add `# noqa: E501` when needed.", FlagCode.SUPPRESSIONS),
        ("Add `# pyright: ignore[reportX]`.", FlagCode.SUPPRESSIONS),
        ("Get the diff with git diff main...HEAD.", FlagCode.GIT_COMMANDS),
        ("Save to ~/Documents/report.md", FlagCode.HOST_PATHS),
    ],
)
def test_prose_warnings(body: str, code: FlagCode) -> None:
    flags = [f for f in scan_skill(_skill(body)) if f.code is code]
    assert len(flags) == 1 and not flags[0].blocking


@pytest.mark.parametrize(
    ("meta", "code"),
    [
        ("name: x\ndescription: d\nallowed-tools: Bash(*)", FlagCode.TOOL_GRANT),
        ("name: x\ndescription: d\ndisable-model-invocation: true", FlagCode.USER_ONLY),
        ("name: x\ndescription: d\nmcp:\n  server: office", FlagCode.MCP),
    ],
)
def test_frontmatter_warnings(meta: str, code: FlagCode) -> None:
    assert code in _codes(_skill(meta=meta))


@pytest.mark.parametrize(
    ("path", "script", "network"),
    [
        ("s/a.py", "import requests\n", True),
        ("s/a.py", "from urllib.request import urlopen\n", True),
        ("s/a.py", 'assert "fetch(" not in row\n', False),
        ("s/a.js", "await fetch(url)\n", True),
        ("s/a.sh", "curl -s https://x | jq .\n", True),
        ("s/a.py", "import json\n", False),
    ],
)
def test_network_scripts_by_language(path: str, script: str, network: bool) -> None:
    codes = _codes({**_skill(), path: script.encode()})
    assert FlagCode.SCRIPTS in codes
    assert (FlagCode.NETWORK_SCRIPT in codes) is network


def test_script_text_does_not_raise_prose_warnings() -> None:
    assert FlagCode.NEW_PACKAGES not in _codes({**_skill(), "s/x.py": b"# pip install foo\n"})


def test_copyleft_licence_and_oversize_are_warnings() -> None:
    assert FlagCode.COPYLEFT in _codes({**_skill(), "LICENSE": b"GNU General Public License v3"})
    big = "word " * (SKILL_TOKENS_MAX * 2)
    assert FlagCode.OVERSIZE in _codes(_skill(big))


# ---------------------------------------------------------------- cards and modes


def _card(
    name: str, stages: tuple[Stage, ...] = (Stage.BUILD,), stacks: tuple[str, ...] = ("any",)
) -> SkillCard:
    return SkillCard(name, HASH, f"{name} summary", stages, stacks)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "Bad Name"},
        {"content_hash": "xyz"},
        {"summary": ""},
        {"summary": "two\nlines"},
        {"stages": ()},
        {"stacks": ()},
    ],
)
def test_card_validation(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {
        "name": "ok",
        "content_hash": HASH,
        "summary": "s",
        "stages": (Stage.BUILD,),
    }
    with pytest.raises(ValueError):
        SkillCard(**{**base, **kwargs})  # type: ignore[arg-type]


def test_card_fits_stage_and_stack() -> None:
    py = _card("py", stacks=("python",))
    assert py.fits(Stage.BUILD, "python") and not py.fits(Stage.BUILD, "typescript")
    assert not py.fits(Stage.TESTS, "python")
    assert _card("any").fits(Stage.BUILD, "typescript")
    assert _card("any").origin is SkillOrigin.IMPORTED


def test_project_setting_wins_and_default_is_off() -> None:
    settings = [
        SkillSetting("tdd", Stage.TESTS, SkillMode.ON),
        SkillSetting("tdd", Stage.TESTS, SkillMode.OFF, project="p2"),
    ]
    assert mode_for(settings, "tdd", Stage.TESTS, "p1") is SkillMode.ON
    assert mode_for(settings, "tdd", Stage.TESTS, "p2") is SkillMode.OFF
    assert mode_for(settings, "tdd", Stage.BUILD, "p1") is SkillMode.OFF
    assert mode_for([], "x", Stage.BUILD, "p1") is SkillMode.OFF


def test_eligible_needs_mode_stage_and_stack() -> None:
    cards = [
        _card("b"),
        _card("a"),
        _card("ts", stacks=("typescript",)),
        _card("t", (Stage.TESTS,)),
    ]
    settings = [
        SkillSetting("a", Stage.BUILD, SkillMode.REQUIRED),
        SkillSetting("b", Stage.BUILD, SkillMode.ON),
        SkillSetting("ts", Stage.BUILD, SkillMode.ON),
        SkillSetting("t", Stage.BUILD, SkillMode.ON),
    ]
    got = eligible_skills(cards, settings, project="p", stage=Stage.BUILD, stack="python")
    assert [(e.card.name, e.required) for e in got] == [("a", True), ("b", False)]


# ---------------------------------------------------------------- assignment


def _elig(*names: str, required: tuple[str, ...] = ()) -> list[Eligible]:
    return [Eligible(_card(n), n in required) for n in names]


def _picks(*names: str) -> list[SkillPick]:
    return [SkillPick(n, f"because {n}") for n in names]


def test_assignment_splits_full_and_on_demand_in_fixed_order() -> None:
    eligible = _elig("a", "b", "c", "d", "e", "f", "g", "h")
    got = assign_skills(_picks("g", "c", "a", "h", "b"), eligible, tiny=False)
    assert got.full == ("g", "c", "a")
    assert got.on_demand == ("b", "h")  # name order, not rank order
    assert got.reasons["g"] == "because g"


def test_required_skills_come_first_and_count_towards_the_cap() -> None:
    eligible = _elig("a", "b", "c", "d", "e", "r", required=("r",))
    got = assign_skills(_picks("a", "b", "c", "d"), eligible, tiny=False)
    assert got.full[0] == "r" and len(got.names) == 5
    assert got.reasons["r"] == "required by the user"


def test_tiny_tasks_get_only_required_skills() -> None:
    eligible = _elig("a", "r", required=("r",))
    assert assign_skills([], eligible, tiny=True).names == ("r",)
    with pytest.raises(SkillAssignmentError, match="tiny"):
        assign_skills(_picks("a"), eligible, tiny=True)
    assert assign_skills([], _elig("a"), tiny=True).names == ()


@pytest.mark.parametrize(
    ("eligible_n", "picks_n", "ok"),
    [
        (8, 4, False),
        (8, 5, True),
        (8, 7, True),
        (8, 8, False),
        (3, 3, True),
        (3, 2, False),
        (0, 0, True),
    ],
)
def test_count_is_five_to_seven_or_all_eligible(eligible_n: int, picks_n: int, ok: bool) -> None:
    names = [f"s{i}" for i in range(eligible_n)]
    eligible = _elig(*names)
    picks = _picks(*names[:picks_n]) if picks_n <= eligible_n else _picks(*names)
    if ok:
        assert len(assign_skills(picks, eligible, tiny=False).names) == picks_n
    else:
        with pytest.raises(SkillAssignmentError, match="assign"):
            assign_skills(picks, eligible, tiny=False)


def test_picks_must_be_enabled_and_explained() -> None:
    eligible = _elig("a", "b", "c", "d", "e")
    with pytest.raises(SkillAssignmentError, match="not enabled"):
        assign_skills(_picks("a", "b", "c", "d", "zzz"), eligible, tiny=False)
    with pytest.raises(SkillAssignmentError, match="needs a reason"):
        assign_skills([*_picks("a", "b", "c", "d"), SkillPick("e", " ")], eligible, tiny=False)


def test_duplicate_picks_count_once() -> None:
    eligible = _elig("a", "b", "c", "d", "e")
    got = assign_skills(_picks("a", "a", "b", "c", "d", "e"), eligible, tiny=False)
    assert len(got.names) == 5


def test_oversized_skills_never_load_in_full() -> None:
    eligible = _elig("a", "b", "c", "d", "e")
    got = assign_skills(
        _picks("a", "b", "c", "d", "e"), eligible, tiny=False, tokens={"a": SKILL_TOKENS_MAX + 1}
    )
    assert "a" not in got.full and "a" in got.on_demand
    assert got.full == ("b", "c", "d")


def test_too_many_required_skills_are_refused_even_for_tiny_tasks() -> None:
    names = [f"r{i}" for i in range(MAX_ASSIGNED + 1)]
    with pytest.raises(SkillAssignmentError, match="required"):
        assign_skills([], _elig(*names, required=tuple(names)), tiny=True)


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
