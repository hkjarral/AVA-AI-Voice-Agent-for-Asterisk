# Deferred browser harness contract

The owner deferred browser harness parity while the current pilot remains Telegram first. These three unchanged future assertions are preserved as an explicit contract outside the existing default `testpaths = tests`. There is no skip, xfail or CI exclusion. The normal browser test module retains current optional-package-off compatibility and cross-account proposal authorization checks.

Run from the repository root with the existing test environment:

```sh
python -m pytest -q qualification/browser_parity/test_browser_harness_contract.py
```

At the b012 implementation this deliberately reports **three failures**: Ask AVA bypasses the signed harness, repeated request identity repeats model work, and uncertain harness handoff is never exercised. This is recorded unfinished work, not browser parity certification. Keep these assertions for the browser implementation lane; follow the independently accepted negotiated browser wire contract before implementing the future feature.
