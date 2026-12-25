"""B11: machine learning at CPU scale: seeded, measured on held-out data, typed."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from ark.agent.acceptance import tests_prompt as make_tests_prompt
from ark.agent.direction import ML_DESIGN_RULES, ML_SPEC_NOTE, design_prompt, spec_prompt
from ark.agent.plan import ML_PLAN_RULES, plan_prompt
from ark.agent.research import scope_prompt
from ark.app import acceptance_tests as at
from ark.app.acceptance_tests import ml_problems
from ark.app.scaffold import with_untyped_libraries
from ark.domain.intake import SupportedScope
from ark.domain.plan import Mark, PlanTask
from ark.domain.spec import ML_SAFETY, check_spec, safety_problems
from ark.verify import load_pack, materialize_template
from ark.verify.project_packages import PackagePin, gpu_packages, untyped_libraries

ROOT = Path(__file__).resolve().parents[1]
PY = load_pack(ROOT / "packs" / "python")
SCOPE = SupportedScope({"ml_model": "machine learning model"}, ("python",))


def test_the_python_pack_builds_ml_models() -> None:
    assert dict(PY.project_kinds)["ml_model"] == "machine learning model (CPU)"
    assert "a machine-learning model is `ml_model`" in scope_prompt("b")


def spec_of(texts: list[str]) -> Any:
    raw = {
        "goals": ["g"],
        "criteria": [
            {"id": f"C{i}", "text": t, "check": "test", "source": "brief"}
            for i, t in enumerate(texts, start=1)
        ],
        "assumptions": [],
        "out_of_scope": [],
    }
    checked = check_spec(raw, stored=True)
    assert checked.spec is not None
    return checked.spec


def test_an_ml_spec_needs_its_seed_and_held_out_criteria() -> None:
    bare = spec_of(["accuracy is at least 0.9"])
    assert len(safety_problems(bare, "ml_model")) == len(ML_SAFETY)
    full = spec_of(
        [
            "accuracy is at least 0.9 on the held-out 20%",
            "training twice with the same seed gives the same predictions",
        ]
    )
    assert safety_problems(full, "ml_model") == []


def prompts(kind: str) -> tuple[str, str, str, str]:
    spec = spec_prompt(
        title="t",
        brief="b",
        answers="",
        research="",
        scope=SCOPE,
        kind=kind,
        language="python",
        skills_section="",
    )
    design = design_prompt(
        title="t",
        spec="s",
        research="",
        scope=SCOPE,
        language="python",
        pack_guidance="",
        skills_section="",
        kind=kind,
    )
    plan = plan_prompt(
        title="t", spec="s", architecture="a", pack_guidance="", skills_section="", kind=kind
    )
    tests = make_tests_prompt(
        title="t",
        task_title="t",
        goal="g",
        instructions="i",
        criteria=[("C1", "x")],
        manual=(),
        provided=(),
        stubs={},
        used=(),
        test_file="tests/acceptance/test_t1.py",
        existing={},
        skills_section="",
        kind=kind,
    )
    return spec, design, plan, tests


def test_the_ml_rules_reach_an_ml_projects_sessions_only() -> None:
    spec, design, plan, tests = prompts("ml_model")
    assert ML_SPEC_NOTE in spec and ML_DESIGN_RULES in design and ML_PLAN_RULES in plan
    assert "random_state=0" in tests and "typing.cast" in tests
    other = prompts("cli")
    assert ML_SPEC_NOTE not in other[0] and ML_DESIGN_RULES not in other[1]
    assert ML_PLAN_RULES not in other[2] and "random_state=0" not in other[3]


def test_ml_tests_are_seeded_and_download_nothing() -> None:
    assert ml_problems("model = LogisticRegression(random_state=0)\n") == []
    assert ml_problems("rng = np.random.default_rng(0)\n") == []
    assert any("seed" in p for p in ml_problems("model = LogisticRegression()\n"))
    fetched = ml_problems("data = fetch_openml('mnist_784')\nrandom_state = 0\n")
    assert len(fetched) == 1 and "no network" in fetched[0]


def test_only_an_ml_projects_tests_must_be_seeded() -> None:
    task = PlanTask(
        tid="T1",
        title="Model",
        goal="g",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/iris/model.py",),
        provides=(),
        stubs={},
        uses=(),
        mark=Mark.ROUTINE,
        mark_reason="small",
        refactor=False,
        instructions="i",
    )

    def unseeded(kind: str) -> bool:
        view = at._TaskView(  # pyright: ignore[reportPrivateUsage]
            task, ("C1",), (), frozenset(), frozenset(), frozenset({"iris"}), False, kind=kind
        )
        content = "def test_c1_x() -> None:\n    assert True\n"
        return any("seed every split" in p for p in at.static_problems(content, view))

    assert unseeded("ml_model") and not unseeded("cli")


def pin(name: str) -> PackagePin:
    return PackagePin(name, "1.0", "a" * 64, f"https://files.pythonhosted.org/{name}.whl", False)


def test_gpu_runtimes_are_named_and_cpu_packages_are_not() -> None:
    pins = [pin("numpy"), pin("nvidia-cublas-cu12"), pin("triton"), pin("scikit-learn")]
    assert gpu_packages(pins) == ["nvidia-cublas-cu12", "triton"]


def wheel(tmp_path: Path, name: str, members: list[str]) -> Path:
    path = tmp_path / f"{name}-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        for member in members:
            zf.writestr(member, "")
    return path


def test_untyped_modules_are_those_without_py_typed_or_a_stub_package(tmp_path: Path) -> None:
    wheels = [
        wheel(
            tmp_path, "scikit_learn", ["sklearn/__init__.py", "scikit_learn-1.0.dist-info/RECORD"]
        ),
        wheel(tmp_path, "numpy", ["numpy/__init__.py", "numpy/py.typed"]),
        wheel(tmp_path, "scipy", ["scipy/__init__.py", "_private/__init__.py"]),
        wheel(tmp_path, "scipy_stubs", ["scipy-stubs/__init__.pyi"]),
        wheel(tmp_path, "six", ["six.py"]),
    ]
    assert untyped_libraries(wheels) == ["six", "sklearn"]


def test_the_untyped_list_is_written_replaced_and_removed() -> None:
    files = {"pyproject.toml": materialize_template(PY)["pyproject.toml"]}
    once = with_untyped_libraries(files, ["sklearn"])["pyproject.toml"].decode()
    assert 'typeCheckingMode = "strict"\nallowedUntypedLibraries = ["sklearn"]' in once
    twice = with_untyped_libraries({"pyproject.toml": once.encode()}, ["six", "sklearn"])
    text = twice["pyproject.toml"].decode()
    assert text.count("allowedUntypedLibraries") == 1 and '["six", "sklearn"]' in text
    gone = with_untyped_libraries(twice, [])["pyproject.toml"].decode()
    assert "allowedUntypedLibraries" not in gone
    assert with_untyped_libraries({}, ["x"]) == {}
