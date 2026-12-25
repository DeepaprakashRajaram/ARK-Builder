# B11 machine learning at CPU scale: review

Branch `b11-ml`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B11-brief.md).

## What was built

- **`ml_model`** in the Python pack, with spec, design, plan and test rules. The required safety criteria, checked in code: the same seed gives the same results, and quality is measured on held-out data.
- **GPU libraries refused:** `gpu_packages` names them in a resolution, and the resolver refuses it with the reason. This applies to every Python project, not only ML ones.
- **`untyped_libraries(wheels)`:** the locked wheels' top-level modules that have no `py.typed` and no `-stubs` package.
- **`with_untyped_libraries`:** writes, replaces or removes `allowedUntypedLibraries` under `[tool.basedpyright]`. It is called at scaffold, at a later milestone, and when a package is added mid-build.
- **Test checks:** an ML project's test file must seed, and must not download data.

## Checks without the plan

| Check (real sandbox) | Result |
| :--- | :--- |
| A scikit-learn project | Resolved through B1, installed offline, and passes every stage, strict types included. It trains, reaches 0.9 accuracy on held-out iris data, reproduces with the same seed, and refuses bad rows |
| An unseeded, one-iteration model | Fails its accuracy test |

## Found, fixed

1. **Strict types failed on scikit-learn:** 25 errors from its untyped members and values. `allowedUntypedLibraries` takes away the member errors, and `cast` at the boundary handles the rest (0 errors in the sandbox). The rules now say so, because `# pyright: ignore` is refused as a suppression.
2. **`load_iris()` returns a union:** with `return_X_y=True` and one `cast`, it type-checks. The sandbox project shows the pattern.

3. **The scope check could not name `ml_model`:** the kind was in the pack, but missing from the classifier's list. `test_every_pack_kind_is_one_the_scope_check_can_name` caught it in the first full check.

## Not done here

- PyTorch, TensorFlow and GPUs: beyond CPU scale, and refused at resolution.
- The later-milestone call of `with_untyped_libraries` has no test of its own. It is the same call as the scaffold's and the mid-build one, which are tested.
- A live trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,994 passed, 1 skipped, 84 deselected (after the fix below).
- `tools/prove_tests.py`: exit 0, all 339 mutations caught (12 new for B11).
- Real-sandbox tests (ML 2): exit 0, 2 passed. `sbx ls` is empty afterwards.
