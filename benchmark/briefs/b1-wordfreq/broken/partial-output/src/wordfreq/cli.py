"""wordfreq command-line interface (reference solution)."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence

WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


class ReadError(Exception):
    """An input could not be read."""


def tokenize(text: str, case_sensitive: bool) -> list[str]:
    words = WORD_RE.findall(text)
    return words if case_sensitive else [w.lower() for w in words]


def count_words(
    texts: Iterable[str],
    *,
    case_sensitive: bool = False,
    min_length: int = 1,
    stopwords: frozenset[str] = frozenset(),
) -> list[tuple[str, int]]:
    counter: Counter[str] = Counter()
    for text in texts:
        for word in tokenize(text, case_sensitive):
            if len(word) >= min_length and word not in stopwords:
                counter[word] += 1
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))


def _read_path(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.buffer.read().decode("utf-8")
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReadError(f"wordfreq: cannot read {path}: {exc}") from exc


def _load_stopwords(path: str, case_sensitive: bool) -> frozenset[str]:
    words: set[str] = set()
    for line in _read_path(path).splitlines():
        word = line.strip()
        if not word or word.startswith("#"):
            continue
        words.add(word if case_sensitive else word.lower())
    return frozenset(words)


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more: {value!r}")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wordfreq", description="Count word frequencies.")
    parser.add_argument("files", nargs="*", help="input files; '-' or none reads stdin")
    parser.add_argument("--top", type=_positive_int, default=10)
    parser.add_argument("--min-length", type=_positive_int, default=1)
    parser.add_argument("--stopwords")
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--format", choices=["text", "json", "csv"], default="text")
    return parser


def _render(rows: Sequence[tuple[str, int]], fmt: str) -> str:
    if fmt == "json":
        payload = [{"word": word, "count": count} for word, count in rows]
        return json.dumps(payload, ensure_ascii=False) + "\n"
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["word", "count"])
        writer.writerows(rows)
        return buffer.getvalue()
    return "".join(f"{count}\t{word}\n" for word, count in rows)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    paths: list[str] = args.files or ["-"]
    try:
        stopwords = (
            _load_stopwords(args.stopwords, args.case_sensitive)
            if args.stopwords
            else frozenset()
        )
    except ReadError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    texts: list[str] = []
    for path in paths:
        try:
            texts.append(_read_path(path))
        except ReadError as exc:
            sys.stderr.write(f"{exc} (skipped)\n")
    rows = count_words(
        texts,
        case_sensitive=args.case_sensitive,
        min_length=args.min_length,
        stopwords=stopwords,
    )[: args.top]
    out = _render(rows, args.format)
    sys.stdout.buffer.write(out.encode("utf-8"))
    sys.stdout.flush()
    return 0
