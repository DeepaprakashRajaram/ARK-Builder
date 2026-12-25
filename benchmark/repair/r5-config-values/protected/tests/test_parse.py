import pytest

from settings.errors import ConfigError
from settings.parse import parse_config


def test_simple_pairs() -> None:
    assert parse_config("a = 1\nb=two\n") == {"a": "1", "b": "two"}


def test_value_may_contain_equals() -> None:
    assert parse_config("url = http://x/?q=1&r=2") == {"url": "http://x/?q=1&r=2"}


def test_quoted_value_keeps_spaces_and_hash() -> None:
    assert parse_config('title = "  Big # Day  "') == {"title": "  Big # Day  "}


def test_inline_comment_is_dropped() -> None:
    assert parse_config("port = 8080 # default") == {"port": "8080"}


def test_comment_and_blank_lines_are_ignored() -> None:
    assert parse_config("# hello\n\n   \nk = v\n") == {"k": "v"}


def test_line_without_equals_raises() -> None:
    with pytest.raises(ConfigError, match="line 2"):
        parse_config("a = 1\nnonsense\n")
