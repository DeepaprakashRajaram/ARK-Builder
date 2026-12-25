# Brief: semverlite

Kind: library · Language: Python 3.10+ · Packages: standard library only

I need a small library for Semantic Versioning 2.0.0 version strings: parse them, compare them, bump them and check them against ranges.

## Package

`semverlite`, in `src/semverlite/`. Public API:

```python
parse(text: str) -> Version
bump(version: Version | str, part: str) -> Version      # part: "major", "minor" or "patch"
satisfies(version: Version | str, range_: str) -> bool
class Version:  # Version(major, minor, patch, prerelease=(), build=())
                # attributes: major, minor, patch (int), prerelease (tuple of int | str), build (tuple of str)
```

## Parsing

- The format is `MAJOR.MINOR.PATCH`, optionally followed by `-PRERELEASE` and then `+BUILD`, exactly as in SemVer 2.0.0.
- Numbers have no leading zeros. Numeric prerelease identifiers also have no leading zeros. Build identifiers may have them.
- Identifiers use only `0-9`, `A-Z`, `a-z` and `-`, and none may be empty.
- A leading `v` and surrounding whitespace are **not** accepted.
- Invalid text raises `ValueError`. A non-string raises `TypeError`.
- In `prerelease`, numeric identifiers are `int` and others are `str`: `parse("1.0.0-alpha.1").prerelease == ("alpha", 1)`.
- `str(version)` gives back the canonical text.

## Comparing

- `<`, `<=`, `>`, `>=` and `==` follow SemVer precedence. Build metadata is ignored, so `1.0.0+a == 1.0.0+b`, and their hashes are equal.
- A prerelease is lower than its release. Prerelease identifiers compare one by one: numbers numerically, text in ASCII order, numbers lower than text, and a shorter list lower when all earlier identifiers are equal.

## Bumping

`bump` increases the named part, sets lower parts to zero, and drops prerelease and build. For example, `1.2.3-rc.1` bumped by `patch` gives `1.2.4`. An unknown part raises `ValueError`.

## Ranges

- A range is one or more groups separated by `||`. A version satisfies the range if it satisfies any group.
- A group is one or more comparators separated by spaces, and all must hold.
- Comparators are `=`, `>`, `>=`, `<` or `<=` followed directly by a full version (`>=1.2.3`), a bare version (meaning `=`), `^VERSION` or `~VERSION`. There is no space between the operator and the version.
- `^1.2.3` means `>=1.2.3 <2.0.0`. `^0.2.3` means `>=0.2.3 <0.3.0`. `^0.0.3` means `>=0.0.3 <0.0.4`.
- `~1.2.3` means `>=1.2.3 <1.3.0`.
- **Prereleases:** a version with a prerelease satisfies a group only if some comparator in that group has a prerelease *and* the same major, minor and patch. So `1.2.3-beta.4` satisfies `>=1.2.3-beta.2`, but `1.2.4-beta` does not satisfy `>=1.2.3`.
- An invalid range raises `ValueError`.

## Acceptance criteria

1. Every valid SemVer 2.0.0 string parses, and every invalid one is rejected.
2. Ordering matches the SemVer 2.0.0 precedence rules, including its example chain.
3. Bumping and ranges behave as described, including `0.x` carets and the prerelease rule.
