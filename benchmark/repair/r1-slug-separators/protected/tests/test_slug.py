from textkit.slug import slugify


def test_punctuation_becomes_one_dash() -> None:
    assert slugify("Hello, World!") == "hello-world"


def test_runs_of_spaces_collapse() -> None:
    assert slugify("  a   b  ") == "a-b"


def test_accents_fold_to_ascii() -> None:
    assert slugify("Crème brûlée") == "creme-brulee"


def test_only_separators_gives_empty() -> None:
    assert slugify(" --- ") == ""


def test_digits_are_kept() -> None:
    assert slugify("Room 101") == "room-101"
