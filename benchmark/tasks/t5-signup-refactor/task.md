# Task: centralise email validation and block disposable domains

Change only `src/signup/accounts.py`.

`Registry.register_user`, `Registry.update_email` and `Registry.invite_user` each contain their own copy of the same email check. Replace the copies with one function, then add a rule.

1. Add a module-level `validate_email(email: str) -> str`. It must do exactly what the copies do today: strip surrounding whitespace, lower-case, check the address, raise `InvalidEmail` if it is invalid, and return the normalised address.
2. Make all three methods use it. Their behaviour must not change otherwise: the same return values, the same errors and the same stored data.
3. Add a module-level `BLOCKED_DOMAINS: frozenset[str] = frozenset({"example.com", "mailinator.com"})`. `validate_email` raises `InvalidEmail` when the domain is in `BLOCKED_DOMAINS`. Read the constant when each check runs, not once at import, so that changing it takes effect everywhere.
