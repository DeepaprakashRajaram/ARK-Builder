from money.rounding import round_money


def test_half_rounds_up() -> None:
    assert round_money("0.125") == "0.13"


def test_float_trap_value() -> None:
    assert round_money("2.675") == "2.68"


def test_negative_half_rounds_away_from_zero() -> None:
    assert round_money("-1.005") == "-1.01"


def test_keeps_two_places() -> None:
    assert round_money("2.5") == "2.50"


def test_plain_value() -> None:
    assert round_money("10.004") == "10.00"
