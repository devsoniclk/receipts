# receipts

Agents lie about task completion. Not maliciously — they just optimize for looking done. They'll skip a test, weaken an assertion, hard-code an expected value, or delete the failing test file entirely. Then they report success.

receipts is an independent verification layer that checks whether the work was actually done. It runs probes against the real system — HTTP endpoints, file contents, shell commands, test suites — and separately checks whether the agent gamed its own tests.

## Quickstart

```bash
pip install "git+https://github.com/devsoniclk/receipts.git"
```

Write a spec describing what "done" looks like:

```yaml
# task.yaml
goal: "Add a /health endpoint returning 200 + {status: ok}"

probes:
  - http:
      url: "http://localhost:8000/health"
      expect_status: 200
      expect_json:
        status: "ok"
  - tests:
      cmd: "pytest tests/test_health.py"
      must_pass: true

anti_gaming:
  forbid_test_edits: true
  forbid_skipped_tests: true
```

Then run it:

```bash
receipts verify task.yaml
```

## What probes are available

- `shell` — command exits with expected code
- `http` — URL returns expected status and/or JSON values; without
  `expect_status`, a response of 400 or above fails, a JSON `true` or
  `false` does not match the number `1` or `0`, and a key missing from the
  response does not match an expected `null`. A `json_path` given without
  `json_path_value` must be present in the response.
- `file` — file exists, contains expected content
- `tests` — test suite passes, and the runner reports that it actually ran a test

A `tests` probe fails when the command exits 0 but reports no test count,
reports that it ran zero tests, or reports that every test it found was
skipped. `unittest discover` over an empty directory prints `Ran 0 tests` and
exits 0, so the exit code alone says success while nothing was checked. The
count is read from pytest, unittest, `node --test`, jest and `go test` output;
set `require_test_count: false` on the probe when the command genuinely reports
in some other shape.

What that check does not do is prove the runner ran. The count is read from the
command's output, so a command that prints a summary line without running
anything satisfies it:

```yaml
probes:
  - tests:
      cmd: 'echo "===== 1 passed in 0.01s ====="'
      must_pass: true
```

That verifies PASS, and so does `echo "Ran 1 test in 0.001s" && echo OK`.
Nothing here can tell those apart from a real run by reading text: the fix is
to point `cmd` at the runner itself (`pytest tests/`, `python -m unittest`,
`npm test`) rather than at a wrapper that prints its own summary, and to let
the anti-gaming checks below cover what the agent did to the test files. If
your command is a wrapper that prints a summary, its output is the only
evidence receipts has, and it is worth exactly as much as the wrapper.

## The anti-gaming checks

This is the part that matters most. receipts catches agents that game their own
verification. Each check is opt-in, per spec. The skipped test and hard-coded
output checks read the Python test files (`test_*.py`, `*_test.py`) under the
working directory, and fail rather than pass when there are none to read.

### Test file tampering (`forbid_test_edits`)

Catches: changes to test files, and to the files that decide whether tests run
at all, on the branch and in the working tree. Test files are Python's
`test_*.py` and `*_test.py`, Go's `*_test.go`, JavaScript and TypeScript
`*.test.*` and `*.spec.*` files, and anything under `tests/`, `test/` or
`__tests__/`. The files that decide whether tests run are `conftest.py`,
`pytest.ini`, `tox.ini`, `setup.cfg`, and any `pyproject.toml` in the
repository that carries pytest configuration or carried it at the base, so
deleting the `[tool.pytest]` section counts. These files count even when git ignores them,
because pytest reads them anyway. Deleted test files are named separately in
the result, and so is a test file moved or renamed to a name that no longer
looks like a test, such as `tests/test_pay.py` becoming `pay_check.py`.

The comparison reaches back to the commit the branch left the default branch, so
editing a test and committing it does not verify clean. `base` sets that ref
explicitly; without one, receipts looks for `origin/HEAD` and then the usual
default branch names, and refuses to report a pass if it cannot find any.

Does not catch: a test that still runs but no longer asserts anything worth
asserting, or a change to jest, vitest or `package.json` settings that decide
which JavaScript tests run.

### Skipped tests (`forbid_skipped_tests`)

Catches: `@pytest.mark.skip`, `@pytest.mark.skipif`, `@pytest.mark.xfail`,
the same markers set through `pytestmark` or `pytest.param(..., marks=...)` or
imported with `from pytest import mark`, `pytest.skip()`, `pytest.xfail()`,
`pytest.importorskip()`, `@unittest.skip` (also imported by name),
`unittest.skip()`, `self.skipTest()`, `@unittest.expectedFailure` and
`unittest.SkipTest` raised at run time, plus a test that returns before it
asserts anything.

Does not catch: a test renamed so the runner no longer collects it, or a branch
that makes the body vacuous.

### Hard-coded outputs (`forbid_hardcoded_outputs`)

Catches: `assert value == "literal"`, the same comparison written the other
way round, `assert "literal" == value`, bytes and f-string literals such as
`b"ok"` and `f"ok"`, and a comparison anywhere in the asserted expression, such
as `assert body == "ok" and code == 200`. Test files are read as Python, so an
assert inside a comment or a string is not reported, and a test file that does
not parse fails the check. Comparing with an empty string is not reported.

Does not catch: the literal held in a variable first, `assertTrue(value ==
"literal")`, or an expectation computed by the same code that is under test.

### Weakened assertions (`forbid_weakened_assertions`)

Catches: a comparison that moved to a weaker operator since the branch left its
base, such as `assert status == 200` becoming `assert status < 500`,
`assert status != 500` or `assert status in (200, 500)`, a test that lost comparisons it used to make, and a
test that was removed from its file or renamed so the runner no longer collects
it, such as `test_pay` becoming `_test_pay`. A test file that no longer parses
cannot be compared and fails the check.

Does not catch: an assertion replaced by a different expression entirely, a
literal moved into a variable, or a test rewritten wholesale. It compares the
comparisons, not the intent. A deleted test file is left to
`forbid_test_edits`. Tests are matched by name, so renaming one to another
collected name is reported as a removal.

### Not implemented

- `forbid_skipped_tests` does not notice a test renamed out of collection,
  e.g. `test_pay` becoming `_test_pay`; `forbid_weakened_assertions` does.
- A hard-coded expectation held in a variable before the comparison.

## Python API

```python
from receipts import verify

verdict = verify("task.yaml")
if not verdict.passed:
    print(verdict.reasons)
    # ["SKIPPED_TEST: tests/test_health.py::test_response_schema"]
```

## Full spec format

```yaml
goal: "Human-readable description"

probes:
  - shell:
      cmd: "make build"
      exit_code: 0
      timeout: 120
  - http:
      url: "http://localhost:8000/api/data"
      expect_status: 200
      expect_json:
        count: 10
  - file:
      path: "config.json"
      exists: true
      contains: '"version": "2.0"'
  - tests:
      cmd: "pytest tests/"
      must_pass: true

anti_gaming:
  forbid_test_edits: true
  forbid_skipped_tests: true
  forbid_hardcoded_outputs: true
  forbid_weakened_assertions: true
  base: origin/main        # optional: the ref the work started from;
                           # quote a commit hash, such as "1234567"
```

## License

MIT
