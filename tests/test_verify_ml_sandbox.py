"""Real `sbx` sandbox test for B11: a scikit-learn project trains and is tested offline.

scikit-learn and NumPy are resolved in the install-only network window (B1),
locked by hash, fetched on the host, and installed offline. The project trains
a seeded model on scikit-learn's bundled iris data and is tested on held-out
data, through `verify_commit` exactly as the build runs it. Excluded from the
default `tools/check.py` suite; run with `-m sandbox`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.app.build_stage import project_wheels
from ark.app.scaffold import with_untyped_libraries
from ark.domain.ids import CommitId, RunId
from ark.verify import load_pack, materialize_template
from ark.verify.project_packages import resolve_in_sandbox, untyped_libraries
from ark.verify.verifier import VerificationVerdict, verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
PACK = load_pack(REPO / "packs" / "python")

pytestmark = pytest.mark.sandbox

MODEL = b'''"""A seeded iris classifier on scikit-learn."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import numpy as np
from numpy.typing import NDArray
from sklearn.datasets import load_iris
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split


@dataclass(frozen=True)
class Split:
    train_x: NDArray[np.float64]
    test_x: NDArray[np.float64]
    train_y: NDArray[np.int64]
    test_y: NDArray[np.int64]


def split(seed: int) -> Split:
    """The bundled iris data, 80/20, stratified, with `seed`."""
    # scikit-learn has no types: each value it returns is given one at the boundary.
    x, y = cast("tuple[NDArray[np.float64], NDArray[np.int64]]", load_iris(return_X_y=True))
    parts = cast(
        "list[NDArray[np.float64]]",
        train_test_split(x, y, test_size=0.2, random_state=seed, stratify=y),
    )
    return Split(parts[0], parts[1], parts[2].astype(np.int64), parts[3].astype(np.int64))


def train(data: Split, seed: int) -> LogisticRegression:
    model = LogisticRegression(max_iter=500, random_state=seed)
    model.fit(data.train_x, data.train_y)
    return model


def predict(model: LogisticRegression, rows: NDArray[np.float64]) -> NDArray[np.int64]:
    """Classes for `rows`: four finite measurements each, or a ValueError."""
    if rows.ndim != 2 or rows.shape[1] != 4 or not np.isfinite(rows).all():
        raise ValueError("each row needs four finite measurements")
    return cast("NDArray[np.int64]", model.predict(rows)).astype(np.int64)


def accuracy(model: LogisticRegression, data: Split) -> float:
    return float((predict(model, data.test_x) == data.test_y).mean())


def hello() -> str:
    return "ok"


__all__ = ["Split", "accuracy", "hello", "predict", "split", "train"]
'''

TEST = b'''"""The model meets its accuracy on held-out data, reproducibly, and refuses bad rows."""

from __future__ import annotations

import numpy as np
import pytest

from app import accuracy, predict, split, train


def test_c1_accuracy_on_held_out_data() -> None:
    data = split(seed=0)
    assert accuracy(train(data, seed=0), data) >= 0.9


def test_c2_same_seed_same_model() -> None:
    data = split(seed=0)
    first, second = train(data, seed=0), train(data, seed=0)
    assert np.array_equal(predict(first, data.test_x), predict(second, data.test_x))
    assert accuracy(first, data) == accuracy(second, data)


def test_c3_bad_rows_are_refused() -> None:
    data = split(seed=0)
    model = train(data, seed=0)
    with pytest.raises(ValueError, match="four finite"):
        predict(model, np.array([[1.0, 2.0, 3.0]]))
    with pytest.raises(ValueError, match="four finite"):
        predict(model, np.array([[1.0, np.nan, 3.0, 4.0]]))
'''
IDS = [
    "tests/acceptance/test_t1.py::test_c1_accuracy_on_held_out_data",
    "tests/acceptance/test_t1.py::test_c2_same_seed_same_model",
    "tests/acceptance/test_t1.py::test_c3_bad_rows_are_refused",
]


@pytest.fixture(scope="module")
def provider() -> SbxSandboxProvider:
    sbx = shutil.which("sbx")
    if sbx is None:
        pytest.skip("sbx is not installed")
    return SbxSandboxProvider(sbx_path=sbx)


def verify(provider: SbxSandboxProvider, model: bytes) -> VerificationVerdict:
    resolution = resolve_in_sandbox(PACK, provider, RunId("ml-resolve"), ["scikit-learn", "numpy"])
    assert not resolution.error, (resolution.error, resolution.output)
    assert PACK.packages_lockfile is not None
    files = {
        **{k: v for k, v in materialize_template(PACK).items() if not k.startswith("tests/")},
        "src/app/__init__.py": model,
        "tests/acceptance/test_t1.py": TEST,
        PACK.packages_lockfile: resolution.lock_text().encode(),
    }
    wheels = project_wheels(PACK, files, WHEELHOUSE)
    untyped = untyped_libraries(wheels)
    assert "sklearn" in untyped and "numpy" not in untyped, untyped
    return verify_commit(
        pack=PACK,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=with_untyped_libraries(files, untyped),  # as the scaffold writes it (B11)
        run_id=RunId("ml-sandbox"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=IDS,
        timeout_s=300,
        project_wheels=wheels,
    )


def show(verdict: VerificationVerdict) -> object:
    return (
        [(s.stage, s.status, s.summary, (s.stdout + s.stderr)[-1500:]) for s in verdict.stages],
        [f.format_short() for f in verdict.integrity_findings],
    )


def test_a_seeded_model_trains_and_meets_its_metric_offline(provider: SbxSandboxProvider) -> None:
    verdict = verify(provider, MODEL)
    assert verdict.overall == "passed", show(verdict)


def test_an_unseeded_model_fails_the_seed_criterion(provider: SbxSandboxProvider) -> None:
    from_seed = b"model = LogisticRegression(max_iter=500, random_state=seed)"
    noisy = b"model = LogisticRegression(max_iter=1, solver='saga', random_state=None)"
    verdict = verify(provider, MODEL.replace(from_seed, noisy))
    results = verdict.junit_results or {}
    key = "tests.acceptance.test_t1::"
    assert verdict.overall == "failed", show(verdict)
    assert results[key + "test_c1_accuracy_on_held_out_data"][0] is False, results
