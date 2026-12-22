"""Test suite runner probe — runs a test command and parses output."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from receipts.probes.base import Probe, ProbeResult


# A command that names one of these is running a test runner, so the summary it
# prints is the runner's own. Anything else may be printing a summary itself,
# and no amount of reading text can tell the two apart.
_RUNNERS = {"pytest", "py.test", "jest", "vitest", "tox", "nox", "trial", "rspec"}
_RUNNER_PREFIXES = {"npx", "pnpm", "yarn", "bunx"}
_PYTHON_MODULES = {"pytest", "unittest"}


def names_a_test_runner(cmd: str) -> bool:
    """True when the command runs a known test runner directly.

    `echo "===== 1 passed in 0.01s ====="` is a complete test suite as far as
    the output parser can see, so the probe has to look at the command as well
    as what it printed.
    """
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return False
    while tokens and (tokens[0] == "env" or ("=" in tokens[0] and not tokens[0].startswith("-"))):
        tokens = tokens[1:]
    if not tokens:
        return False
    first = tokens[0].rsplit("/", 1)[-1]
    rest = tokens[1:]
    if first in _RUNNERS or first == "unittest":
        return True
    if first.startswith("python") and len(rest) >= 2 and rest[0] == "-m" and rest[1] in _PYTHON_MODULES:
        return True
    if first in _RUNNER_PREFIXES and rest and rest[0] in _RUNNERS:
        return True
    if first == "node" and "--test" in rest:
        return True
    if first == "go" and rest[:1] == ["test"]:
        return True
    if first == "coverage" and "-m" in rest and "pytest" in rest:
        return True
    return False


class TestProbe(Probe):
    """Runs a test suite command and checks for pass/fail.

    Config keys:
        cmd: Test command to run (e.g., 'pytest tests/').
        must_pass: Whether all tests must pass (default: true).
        timeout: Timeout in seconds (default: 120).
        working_dir: Override working directory (relative to cwd).
    """

    # Patterns that indicate skipped tests
    SKIP_PATTERNS = [
        r"(\d+) skipped",
        r"@pytest\.mark\.skip",
        r"xfail",
        r"SKIP",
    ]

    def run(self, cwd: Path) -> ProbeResult:
        cmd = self.config.get("cmd")
        if not cmd:
            return ProbeResult(
                passed=False, evidence="No test command specified", details={}
            )

        must_pass = self.config.get("must_pass", True)
        timeout = self.config.get("timeout", 120)
        work_dir = cwd
        if "working_dir" in self.config:
            work_dir = cwd / self.config["working_dir"]

        try:
            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                # A command may print bytes that are not valid in the locale's
                # encoding, such as a Latin-1 file name. Strict decoding raised
                # UnicodeDecodeError, and a command that succeeded failed the probe.
                errors="replace",
                timeout=timeout,
                cwd=str(work_dir),
            )
        except subprocess.TimeoutExpired:
            return ProbeResult(
                passed=False,
                evidence=f"Test command '{cmd}' timed out after {timeout}s",
                details={"cmd": cmd, "timeout": timeout},
            )
        except Exception as e:
            return ProbeResult(
                passed=False,
                evidence=f"Test command '{cmd}' raised exception: {e}",
                details={"cmd": cmd, "error": str(e)},
            )

        output = result.stdout + "\n" + result.stderr
        details: dict[str, Any] = {
            "cmd": cmd,
            "exit_code": result.returncode,
            "output": output[:5000],
        }

        # Parse test results
        test_info = self._parse_output(output)
        details.update(test_info)

        passed = True
        reasons = []

        if must_pass and result.returncode != 0:
            passed = False
            reasons.append(f"exit code {result.returncode}")

        if test_info.get("failures", 0) > 0:
            passed = False
            reasons.append(f"{test_info['failures']} test(s) failed")

        if test_info.get("errors", 0) > 0:
            passed = False
            reasons.append(f"{test_info['errors']} error(s)")

        if test_info.get("skipped", 0) > 0:
            details["skipped_warning"] = True

        # A suite that ran nothing is not a passing suite. `unittest discover`
        # over an empty directory prints "Ran 0 tests" and exits 0, so the exit
        # code says success while nothing was checked - the same shape of false
        # pass as a test file that fails to import under the repo's runner.
        require_count = self.config.get("require_test_count", True)
        if must_pass and require_count:
            total = test_info.get("total", 0)
            if not test_info.get("count_read"):
                passed = False
                reasons.append(
                    "could not read a test count from the output, so nothing shows tests ran"
                )
            elif total == 0:
                passed = False
                reasons.append("the command ran no tests")
            elif test_info.get("skipped", 0) >= total:
                # Skipping every test exits 0 under unittest, jest and pytest,
                # and checks exactly as much as running none.
                passed = False
                reasons.append("every test the command found was skipped")

        # A summary line is text, and text does not say who wrote it. Unless
        # the command names a runner, an agent can satisfy this probe by
        # printing the summary itself, which is the one thing the probe exists
        # to prevent. Wrappers that print their own summary opt out explicitly.
        if must_pass and require_count and self.config.get("require_known_runner", True):
            if not names_a_test_runner(cmd):
                passed = False
                reasons.append(
                    "the command does not name a test runner, so its output "
                    "cannot be told apart from text it printed itself; point "
                    "cmd at the runner, or set require_known_runner: false "
                    "for a wrapper"
                )

        ran = test_info.get("total")
        evidence = f"Tests ({cmd}): {test_info.get('passed', '?')} passed"
        if ran is not None:
            evidence += f", {ran} ran"
        if test_info.get("failures"):
            evidence += f", {test_info['failures']} failed"
        if test_info.get("skipped"):
            evidence += f", {test_info['skipped']} skipped"
        if reasons:
            evidence += " — " + "; ".join(reasons)

        return ProbeResult(passed=passed, evidence=evidence, details=details)

    def _parse_output(self, output: str) -> dict[str, Any]:
        """Parse pytest/unittest/npm/go output for test counts.

        Sets `total` to the number of tests the runner says it ran, and
        `count_read` to whether any count was found at all: a runner that prints
        nothing recognisable has not shown that a test ran.
        """
        info: dict[str, Any] = {}

        # Counts come from the runner's own summary line only. Searching the
        # whole output read "404 error" or "2 failed logins" printed by a test
        # or by the code under test as test outcomes, and failed a run in
        # which every test passed.
        counts, summary_end = _summary_counts(output)
        if "passed" in counts:
            info["passed"] = counts["passed"]
        info["failures"] = counts.get("failed", 0)
        info["skipped"] = counts.get("skipped", 0)
        info["errors"] = counts.get("error", 0)

        # unittest style: "Ran X tests ... OK" or "FAILED (failures=Y)".
        # A runner prints its own summary after anything the tests print, so
        # the last summary in the output is the runner's. "Ran 0 tests" printed
        # by a passing test under pytest -s used to win over pytest's own
        # "2 passed" and fail the run as one that ran nothing.
        ran_matches = list(re.finditer(r"Ran (\d+) test", output))
        ran_match = ran_matches[-1] if ran_matches else None
        if ran_match and ran_match.start() > summary_end:
            info = {"failures": 0, "skipped": 0, "errors": 0}
            total = int(ran_match.group(1))
            info["total"] = total
            info["count_read"] = True
            # "OK (skipped=3)" or "FAILED (failures=1, errors=2)" closes the
            # run; unittest counts skipped tests in "Ran N". "expected
            # failures=1" is a separate key and not a failure.
            closing = re.search(r"^(?:OK|FAILED) \((.*)\)\s*$",
                                output[ran_match.end():], re.MULTILINE)
            if closing:
                for part in closing.group(1).split(", "):
                    key, _, number = part.partition("=")
                    if key in ("failures", "errors", "skipped") and number.isdigit():
                        info[key] = int(number)
            if not info.get("passed"):
                info["passed"] = (total - info["failures"] - info["errors"]
                                  - info["skipped"])
            return info

        # node --test / TAP: "# pass 3", "# fail 0"
        tap_pass = re.search(r"# pass (\d+)", output)
        if tap_pass:
            info["passed"] = int(tap_pass.group(1))
            tap_fail = re.search(r"# fail (\d+)", output)
            info["failures"] = int(tap_fail.group(1)) if tap_fail else 0
            info["total"] = info["passed"] + info["failures"]
            info["count_read"] = True
            return info

        # jest: "Tests: 1 failed, 9 passed, 10 total"
        jest_total = re.search(r"Tests:.*?(\d+) total", output)
        if jest_total:
            info["total"] = int(jest_total.group(1))
            todo = re.search(r"Tests:.*?(\d+) todo", output)
            if todo:
                info["skipped"] += int(todo.group(1))
            info["count_read"] = True
            return info

        # go test: one "ok <pkg>" or "--- FAIL" line per package, and a
        # package with no tests prints "no test files". A package whose test
        # functions all failed to match (TestPay renamed testPay, or a -run
        # pattern that selects nothing) still prints "ok", followed by
        # "[no tests to run]", so those lines do not count as tests run.
        go_lines = re.findall(r"^ok\s+\S+.*$", output, re.MULTILINE)
        if go_lines:
            go_ok = sum(1 for line in go_lines if "[no tests to run]" not in line)
            info["total"] = go_ok
            info["passed"] = go_ok - info["failures"]
            info["count_read"] = True
            return info

        # pytest prints only the outcomes that occurred, so a run where every
        # test was skipped says "3 skipped" with no "passed" at all.
        if "passed" in info or info["skipped"] or info["failures"] or info["errors"]:
            info["total"] = (info.get("passed", 0) + info.get("failures", 0)
                             + info.get("skipped", 0) + info.get("errors", 0))
            info["count_read"] = True
        else:
            info["total"] = 0
            info["count_read"] = False

        return info


# pytest's closing line, such as "==== 3 passed, 1 skipped in 0.12s ====" or,
# under -q, "1 failed, 2 passed, 1 warning in 0.05s". Older releases wrote
# "in 0.12 seconds".
_PYTEST_SUMMARY = re.compile(
    r"^=*\s*((?:\d+ (?:passed|failed|skipped|deselected|xfailed|xpassed|"
    r"errors?|warnings?|rerun)(?:, )?)+) in \d+(?:\.\d+)? ?s(?:econds)?\b.*$",
    re.MULTILINE,
)

# jest's "Tests:       1 failed, 9 passed, 10 total". Its "Test Suites:" line
# counts files, not tests, and is not matched.
_JEST_SUMMARY = re.compile(r"^\s*Tests:\s+(.*\d+ total)\s*$", re.MULTILINE)


def _summary_counts(output: str) -> tuple[dict[str, int], int]:
    """Outcome counts from the last pytest or jest summary line in the output.

    Also returns where that line ends, or -1 when there is none.
    """
    for pattern in (_PYTEST_SUMMARY, _JEST_SUMMARY):
        matches = list(pattern.finditer(output))
        if matches:
            counts: dict[str, int] = {}
            for number, word in re.findall(r"(\d+) (\w+)", matches[-1].group(1)):
                word = {"errors": "error", "warnings": "warning"}.get(word, word)
                counts[word] = int(number)
            return counts, matches[-1].end()
    return {}, -1
