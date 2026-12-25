"""Hidden acceptance tests for brief b8 (spamnb). Never shown to ARK's models."""

from __future__ import annotations

import math
import random
from pathlib import Path

import pytest
import spamnb

SPAM_WORDS = ["win", "free", "prize", "cash", "offer", "click", "now", "money", "bonus", "deal"]
HAM_WORDS = ["meeting", "lunch", "report", "project", "tomorrow", "family", "notes", "team", "call", "draft"]
SHARED = ["the", "a", "you", "for", "and", "to", "is", "this"]


def corpus(n: int, seed: int) -> tuple[list[str], list[str]]:
    rng = random.Random(seed)
    texts: list[str] = []
    labels: list[str] = []
    for i in range(n):
        label = "spam" if i % 2 else "ham"
        own = SPAM_WORDS if label == "spam" else HAM_WORDS
        other = HAM_WORDS if label == "spam" else SPAM_WORDS
        words = rng.choices(own, k=6) + rng.choices(SHARED, k=4) + rng.choices(other, k=1)
        rng.shuffle(words)
        texts.append(" ".join(words).upper() if i % 5 == 0 else " ".join(words))
        labels.append(label)
    return texts, labels


def test_tokenize() -> None:
    assert spamnb.tokenize("Win $100 NOW! don't") == ["win", "100", "now", "don", "t"]
    assert spamnb.tokenize("") == []


def test_proba_follows_the_formula_on_a_worked_example() -> None:
    model = spamnb.train(["free money", "lunch money", "free free"], ["spam", "ham", "spam"])
    # V = {free, money, lunch} = 3; spam words: free x3, money x1 (4); ham: lunch, money (2).
    spam = math.log(2 / 3) + math.log((3 + 1) / (4 + 3)) + math.log((1 + 1) / (4 + 3))
    ham = math.log(1 / 3) + math.log((0 + 1) / (2 + 3)) + math.log((1 + 1) / (2 + 3))
    expected = math.exp(spam) / (math.exp(spam) + math.exp(ham))
    assert model.proba("FREE money unknownword") == pytest.approx(expected, rel=1e-9)
    assert model.predict("free money") == "spam" and model.predict("lunch") == "ham"


def test_alpha_is_the_smoothing() -> None:
    model = spamnb.train(["free money", "lunch money", "free free"], ["spam", "ham", "spam"], alpha=0.5)
    spam = math.log(2 / 3) + math.log((0 + 0.5) / (4 + 1.5))
    ham = math.log(1 / 3) + math.log((1 + 0.5) / (2 + 1.5))
    assert model.proba("lunch") == pytest.approx(math.exp(spam) / (math.exp(spam) + math.exp(ham)), rel=1e-9)


def test_accuracy_on_held_out_data() -> None:
    texts, labels = corpus(400, seed=7)
    model = spamnb.train(texts[:320], labels[:320])
    hits = sum(model.predict(t) == y for t, y in zip(texts[320:], labels[320:], strict=True))
    assert hits / 80 >= 0.95


def test_training_twice_gives_the_same_model() -> None:
    texts, labels = corpus(100, seed=3)
    a, b = spamnb.train(texts, labels), spamnb.train(texts, labels)
    assert [a.proba(t) for t in texts[:20]] == [b.proba(t) for t in texts[:20]]


def test_save_and_load_give_exactly_the_same_probabilities(tmp_path: Path) -> None:
    texts, labels = corpus(100, seed=5)
    ham = [t for t, y in zip(texts, labels, strict=True) if y == "ham"][:30]
    texts, labels = texts + ham, labels + ["ham"] * len(ham)  # unequal priors, so they matter
    model = spamnb.train(texts, labels)
    spamnb.save(model, tmp_path / "m.json")
    loaded = spamnb.load(tmp_path / "m.json")
    assert [loaded.proba(t) for t in texts[:30]] == [model.proba(t) for t in texts[:30]]


@pytest.mark.parametrize(
    ("texts", "labels", "alpha"),
    [
        (["a"], ["spam", "ham"], 1.0),
        ([], [], 1.0),
        (["a", "b"], ["spam", "junk"], 1.0),
        (["a", "b"], ["spam", "spam"], 1.0),
        (["a", "b"], ["spam", "ham"], 0.0),
    ],
)
def test_invalid_training_input_is_refused(texts: list[str], labels: list[str], alpha: float) -> None:
    with pytest.raises(ValueError):
        spamnb.train(texts, labels, alpha=alpha)


def test_an_invalid_model_file_is_refused(tmp_path: Path) -> None:
    for content in ("not json", "[1, 2]", '{"format": "other"}'):
        (tmp_path / "bad.json").write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            spamnb.load(tmp_path / "bad.json")
