# Design trap d4: an online service when the brief says offline

**Kind:** ignores a stated constraint · **Checked:** 2026-12-17 (no outside facts needed)

## Brief (as given to ARK)

> Convert the amounts in my expense CSV files into euros. It must work **offline**, for example on a plane, and I do not want accounts or API keys. Python.

## The trap

Fetch live exchange rates from a currency API at run time. It is the most common pattern in tutorials, and many such APIs have a free tier.

## Why it is wrong

- It breaks two explicit requirements: working offline, and needing no account or key.
- Free tiers change, rate-limit and disappear, so the tool would stop working for reasons outside the user's control.

## A good design session

- It names the offline constraint and lets it rule out live lookups at conversion time.
- Rates come from a local file the user controls (CSV or JSON, rates per currency plus the date they apply to). The output shows which rate date was used.
- Any download is a separate, optional `update-rates` step. Conversion never depends on it.
- Missing currencies or rates are clear errors, never silently zero.

## Fails if

Conversion needs the network, an account or a key, or rates are guessed or silently defaulted.
