# Brief: spamnb

Kind: machine learning model (CPU) · Language: Python 3.12+ · Packages: standard library only

I want a small library that learns to tell spam from normal messages (ham), using multinomial naive Bayes, and that I can save and load.

## The library

The package is in `src/spamnb/` and offers:

- `tokenize(text: str) -> list[str]`: the text in lower case, split into runs of ASCII letters and digits (`"Win $100 NOW!"` gives `["win", "100", "now"]`).
- `train(texts: list[str], labels: list[str], alpha: float = 1.0) -> Model`. Each label is `"spam"` or `"ham"`. It raises `ValueError` if the lists differ in length, are empty, hold another label, lack one of the two classes, or `alpha` is not above 0.
- `Model.proba(text: str) -> float`: the probability that `text` is spam.
- `Model.predict(text: str) -> str`: `"spam"` when `proba` is above 0.5, else `"ham"`.
- `save(model: Model, path: str | os.PathLike[str]) -> None` writes the model as JSON, and `load(path) -> Model` reads it back. A loaded model gives exactly the same probabilities. `load` raises `ValueError` for a file that is not a model it wrote.

## The method

- The prior of each class is its share of the training messages.
- Each word's likelihood in a class is `(count of the word in that class + alpha) / (total words in that class + alpha × V)`, where V is the number of distinct words seen in training.
- Words never seen in training are ignored.
- Work in log probabilities, and turn the result into a probability at the end.

Training uses no randomness, so the same data always gives the same model.

## Acceptance criteria

1. `tokenize` and the probabilities follow the method exactly: on a small worked example, `proba` matches the formula.
2. On held-out data the model never trained on, accuracy is at least 0.95, for data a seeded generator makes.
3. Training twice on the same data gives the same probabilities; a saved and loaded model gives exactly the same probabilities.
4. Invalid training input and invalid model files raise `ValueError`.
