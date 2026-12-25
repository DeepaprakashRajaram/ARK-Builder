# B11 brief: machine learning at CPU scale

Eleventh in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)). Live trials wait for the plan's usage reset.

ARK's sandbox has 4 CPUs, 3 GB of memory, and no network or GPU. So "machine learning at CPU scale" means projects that train and use classic models (scikit-learn, NumPy) on data small enough to ship with the project. Each project is measured against thresholds its spec states, and every run reproduces its results.

1. **The kind:** `ml_model`, in the Python pack. Its packages come through B1: they are vetted and resolved in the install-only network window, locked by hash, and installed offline. A probe resolved scikit-learn 1.10 and NumPy 2.5 for CPython 3.14 in 16 s: 7 packages.
2. **Spec:** each quality criterion is a metric, a threshold and the data it is measured on. The data is in the repository (under 5 MB) or generated, and nothing is downloaded. Training for the tests takes under a minute. The required safety criteria:
   - training twice with the same seed gives the same model and metrics;
   - quality is measured on held-out data.
3. **Design:**
   - modules for data, model, evaluation and use;
   - deterministic seeds;
   - `predict` refuses bad input;
   - models saved only in formats the project reads back itself (`skops`, `.npz`, JSON), never by unpickling an outside file.
4. **GPU libraries are refused at resolution:** `nvidia-*`, `triton`, `cuda-*` and `cupy`. PyTorch's PyPI wheels pull these in, at several GB, and the sandbox cannot use them.
5. **Strict types with untyped packages:** scikit-learn ships no types, and strict basedpyright refuses its members. ARK reads the locked wheels. Each top-level module that has no `py.typed` and no `-stubs` package goes into basedpyright's `allowedUntypedLibraries` in `pyproject.toml`. ARK writes this at scaffold, at a later milestone, and when a package is added mid-build. The code gives each value from such a package a type with `typing.cast`, since a `# pyright: ignore` would be refused as a suppression.
6. **Test checks:** an ML project's test file must seed (`random_state=`, `seed`, `default_rng(`) and must not download data (`fetch_*`, `urlretrieve`, `load_dataset`).
