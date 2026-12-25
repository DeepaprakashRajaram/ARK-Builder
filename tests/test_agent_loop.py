"""Tests for loop detection, turn/token caps, and handover notes (S2.4, §7.4-7.5)."""

from __future__ import annotations

from ark.agent.loop import (
    LOOP_REPEAT_LIMIT,
    MAX_PROMPT_TOKENS,
    MAX_SESSION_TURNS,
    ActionFingerprint,
    LoopDetector,
    LoopReason,
    build_handover_note,
    normalize_args,
    result_signature,
)


def test_constants_match_architecture() -> None:
    assert LOOP_REPEAT_LIMIT == 3
    assert MAX_SESSION_TURNS == 60
    assert MAX_PROMPT_TOKENS == 80_000


def test_fingerprint_normalizes_args_regardless_of_key_order() -> None:
    a = normalize_args({"b": 2, "a": 1})
    b = normalize_args({"a": 1, "b": 2})
    assert a == b
    fp = ActionFingerprint("run", a, "ws1", result_signature(False, "fail"))
    assert fp.tool == "run"
    assert fp.workspace_hash == "ws1"


def test_three_identical_fingerprints_stop_at_the_third() -> None:
    det = LoopDetector()
    assert det.record("run", {"argv": ["pytest"]}, "ws1", result_signature(False, "err")) is None
    assert det.record("run", {"argv": ["pytest"]}, "ws1", result_signature(False, "err")) is None
    stop = det.record("run", {"argv": ["pytest"]}, "ws1", result_signature(False, "err"))
    assert stop is not None
    assert stop.reason is LoopReason.IDENTICAL_REPEAT
    assert stop.count == 3


def test_two_step_cycle_repeated_three_times_stops_at_the_third() -> None:
    det = LoopDetector()
    for rep in range(3):
        s1 = det.record("edit_file", {"path": "a.py", "n": 1}, "ws1", result_signature(True, "ok"))
        assert s1 is None
        s2 = det.record("run", {"argv": ["pytest"]}, "ws2", result_signature(False, "fail"))
        if rep < 2:
            assert s2 is None
        else:
            assert s2 is not None
            assert s2.reason is LoopReason.TWO_STEP_CYCLE
            assert s2.count == 3


def test_twenty_edit_then_test_cycles_never_trigger_loop_detection() -> None:
    det = LoopDetector()
    for i in range(20):
        edit_stop = det.record(
            "edit_file",
            {"path": "a.py", "target": f"v{i}", "replacement": f"v{i + 1}"},
            f"ws-before-{i}",
            result_signature(True, "edited a.py"),
        )
        assert edit_stop is None
        test_stop = det.record(
            "run",
            {"argv": ["pytest"]},
            f"ws-after-{i}",
            result_signature(False, f"failed case {i % 2}"),
        )
        assert test_stop is None


def test_turn_cap_stops_at_60_turns() -> None:
    det = LoopDetector()
    for t in range(1, MAX_SESSION_TURNS):
        assert det.record_turn(t) is None
    stop = det.record_turn(MAX_SESSION_TURNS)
    assert stop is not None
    assert stop.reason is LoopReason.TURN_CAP
    assert stop.count == MAX_SESSION_TURNS


def test_prompt_token_cap_stops_at_80_000_tokens() -> None:
    det = LoopDetector()
    assert det.record_prompt_tokens(MAX_PROMPT_TOKENS - 1) is None
    stop = det.record_prompt_tokens(MAX_PROMPT_TOKENS)
    assert stop is not None
    assert stop.reason is LoopReason.TOKEN_CAP
    assert stop.count == MAX_PROMPT_TOKENS


def test_handover_note_includes_facts_and_short_summary() -> None:
    note = build_handover_note(
        criteria=("C1: CLI prints version", "C2: exit code 0"),
        changed_files=("src/app.py", "tests/test_app.py"),
        last_failure="test_version failed: got ''",
        model_summary="Implemented parser; next wire --version flag.",
    )
    rendered = note.render()
    assert "C1: CLI prints version" in rendered
    assert "C2: exit code 0" in rendered
    assert "src/app.py" in rendered
    assert "tests/test_app.py" in rendered
    assert "test_version failed: got ''" in rendered
    assert "Implemented parser; next wire --version flag." in rendered
