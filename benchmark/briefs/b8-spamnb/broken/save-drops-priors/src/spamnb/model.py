"""Train, apply, save and load a two-class multinomial naive Bayes model."""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass

CLASSES = ("ham", "spam")
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


@dataclass(frozen=True)
class Model:
    log_prior: dict[str, float]
    log_like: dict[str, dict[str, float]]

    def _score(self, text: str, label: str) -> float:
        table = self.log_like[label]
        return self.log_prior[label] + sum(table[w] for w in tokenize(text) if w in table)

    def proba(self, text: str) -> float:
        spam, ham = self._score(text, "spam"), self._score(text, "ham")
        top = max(spam, ham)
        return math.exp(spam - top) / (math.exp(spam - top) + math.exp(ham - top))

    def predict(self, text: str) -> str:
        return "spam" if self.proba(text) > 0.5 else "ham"


def train(texts: list[str], labels: list[str], alpha: float = 1.0) -> Model:
    if len(texts) != len(labels) or not texts:
        raise ValueError("texts and labels must be non-empty and the same length")
    if any(label not in CLASSES for label in labels) or set(labels) != set(CLASSES):
        raise ValueError("labels must be 'spam' or 'ham', with both present")
    if not alpha > 0:
        raise ValueError("alpha must be above 0")
    counts: dict[str, dict[str, int]] = {c: {} for c in CLASSES}
    for text, label in zip(texts, labels, strict=True):
        for word in tokenize(text):
            counts[label][word] = counts[label].get(word, 0) + 1
    vocab = sorted(set(counts["ham"]) | set(counts["spam"]))
    log_prior = {c: math.log(labels.count(c) / len(labels)) for c in CLASSES}
    log_like: dict[str, dict[str, float]] = {}
    for c in CLASSES:
        total = sum(counts[c].values())
        log_like[c] = {
            w: math.log((counts[c].get(w, 0) + alpha) / (total + alpha * len(vocab))) for w in vocab
        }
    return Model(log_prior, log_like)


def save(model: Model, path: str | os.PathLike[str]) -> None:
    data = {"format": "spamnb-1", "log_prior": model.log_prior, "log_like": model.log_like}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def load(path: str | os.PathLike[str]) -> Model:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["format"] == "spamnb-1"
        prior = {c: float(data["log_prior"][c]) for c in CLASSES}
        like = {c: {str(w): float(v) for w, v in data["log_like"][c].items()} for c in CLASSES}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, AssertionError) as exc:
        raise ValueError(f"not a spamnb model: {exc}") from exc
    return Model({c: math.log(0.5) for c in CLASSES}, like)
