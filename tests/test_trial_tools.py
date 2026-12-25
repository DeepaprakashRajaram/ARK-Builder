"""The trial tools never show ARK a fixture's hidden sections (S4.3 baseline plan)."""

from __future__ import annotations

from tools.run_design_trial import DEV, brief_of
from tools.trial_helpers import section, without_section


def test_only_the_quoted_brief_reaches_ark_and_the_profile_is_readable() -> None:
    for fixture in sorted(DEV.glob("e*.md")):
        text = fixture.read_text(encoding="utf-8")
        brief = brief_of(fixture)
        profile = section(text, "User profile")
        fails_if = section(text, "Fails if")
        assert brief and profile and fails_if, fixture.name
        assert profile not in brief and fails_if not in brief
        assert "User profile" not in without_section(text, "User profile")
