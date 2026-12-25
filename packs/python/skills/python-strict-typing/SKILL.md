---
name: python-strict-typing
description: How to pass basedpyright strict mode in an ARK Python project without suppression comments, Any, or casts that hide errors.
---

# Python strict typing for ARK

ARK's Python pack runs basedpyright in strict mode, and its integrity lint rejects every new suppression comment (pyright-ignore, type-ignore or noqa comments). You must make the checker agree, not silence it.

## Steps

1. **Annotate every public function, method and module constant** fully: parameters and return type, including `-> None`.
2. **Run the type check** with the pack's command and read each error from the top. Fix the first, then re-run; later errors often follow from it.
3. **Done** when the type check reports 0 errors and you added no suppression comment.

## Fixes for the usual strict errors

| Error | Fix |
| :--- | :--- |
| `reportUnknownVariableType` / `MemberType` | Annotate the variable at creation: `items: list[str] = []`, `counts: dict[str, int] = {}`. |
| `reportUnknownParameterType` | Annotate the parameter. For callbacks use `Callable[[int], str]`. |
| `reportMissingParameterType` on `*args`/`**kwargs` | Give them types: `*args: str`, `**kwargs: int`, or name the real parameters. |
| `reportUnknownArgumentType` from JSON | Parse into a typed value at the boundary: check `isinstance(data, dict)`, then build a dataclass with typed fields. |
| Optional member access | Narrow first: `if value is None: raise ValueError(...)`, then use it. |
| `reportUnusedVariable` | Remove it, or name it `_` when unpacking. |
| `reportPrivateUsage` | Use the public name, or make the name public if other modules need it. |
| `reportUnnecessaryIsInstance` | The type already guarantees it; remove the check. |

## Rules

- **Standard library types:** `list[str]`, `dict[str, int]`, `X | None`, `collections.abc.Iterable`/`Sequence`/`Mapping`/`Callable`. Add `from __future__ import annotations` at the top.
- **Avoid `Any`.** If data really is unknown (parsed JSON), use `object` and narrow with `isinstance`.
- **`cast` only after you checked:** never to make an error go away.
- **Dataclasses and `Protocol`** describe shapes better than dicts of unknown values.
- **Never** add a suppression comment, change the checker's settings, or edit config files: ARK rejects all three.
