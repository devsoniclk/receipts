# Contributing

## Adding an anti-gaming check

A check ships with the cheat it catches, demonstrated, or it does not ship.

That is the rule, and it exists because every gap this repository has had was
invisible from the source. Reading `antigaming.py` said what each check did;
feeding it a cheat said what it missed. The misses were the interesting part:

- `forbid_test_edits` compared against `HEAD`, so an agent that edited a test
  and committed it verified clean.
- The same check watched only files named like tests, so emptying a suite
  through `conftest.py` or `addopts` was not a test edit.
- `forbid_skipped_tests` looked for skip decorators and calls, so a test whose
  first statement was `return` ran nothing and left no marker.
- `forbid_hardcoded_outputs` matched one direction of the comparison, so
  `assert "ok" == value` passed.

Each of those was a real cheat, and each is now a test. So, for a new check:

1. Write the cheat first. A test that makes the check pass without doing the
   work is the specification.
2. Add the check, and make that test fail without it.
3. Add the opposite test: ordinary work must still pass. A check that flags
   honest work is worse than no check, because it teaches people to ignore it.
4. When the check cannot see its subject, it fails and says why. Never a pass.
   `_base_ref` is the model: no base, no verdict.
5. Add a heading to the README saying what the check catches **and what it does
   not**. The second half is the part that makes the first half believable. If
   something is not checked, it goes on the not-implemented list rather than
   being left for a reader to assume.

## Running the tests

```bash
pip install -e .
pytest tests
```

## Commits

One coherent change per commit, with the command you ran and its result in the
message when the change is a fix.
