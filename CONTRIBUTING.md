# Contributing to Atlas Paper

Start from an issue describing the behavior, data assumptions and a way to reproduce it. Keep changes small enough to review. Pull requests should explain what changed and include a regression test.

## Local checks

With Python 3.11 to 3.13 in a virtual environment, run the following from the repository root.

```sh
python -m pip install -e ".[test]"
python -m ruff check atlas tests
python -m pytest -q
```

All automated tests must be offline. Use deterministic fixtures or a mocked transport. Never connect CI to TWS, an account or a live feed. Never include a broker identifier, brokerage export, screenshot of account data, key, report or licensed data in an issue, commit or test.

## Changes to research

- A signal on day t can use only values known at that close. Add a prefix-invariance test.
- Keep train/test labels disjoint. Explain any changes to fill assumptions, risk units, fees and sampling.
- If the holdout influenced your change, describe it as development data. Reserve new dates or forward-test before assessing the revision.
- Document the exact rule in the strategy table. Do not rank strategies using marketing claims.

## Changes to execution

Keep the paper-only checks, session reservation and stop/target linkage intact. Add a failure-path test for each new broker interaction. Add an asset class only with tick, unit, cost, calendar, expiry and permission checks specific to that product.

By contributing you agree to license your changes under the repository's MIT license.
