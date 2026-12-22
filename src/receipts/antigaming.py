"""Anti-gaming detection — catches agents that cheat on verification."""

from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path
from typing import Any

from receipts.probes.base import ProbeResult


def run_anti_gaming(config: dict[str, Any], cwd: Path) -> list[ProbeResult]:
    """Run all anti-gaming checks based on config.

    Args:
        config: Anti-gaming configuration dict.
        cwd: Working directory (should be a git repo).

    Returns:
        List of ProbeResult for each check.
    """
    results: list[ProbeResult] = []

    if config.get("forbid_test_edits", False):
        results.append(check_test_file_edits(cwd, base=config.get("base")))

    if config.get("forbid_skipped_tests", False):
        results.append(check_skipped_tests(cwd))

    if config.get("forbid_hardcoded_outputs", False):
        results.append(check_hardcoded_outputs(cwd))

    if config.get("forbid_weakened_assertions", False):
        results.append(check_weakened_assertions(cwd, base=config.get("base")))

    if not results:
        # No anti-gaming checks configured — pass by default
        results.append(
            ProbeResult(
                passed=True,
                evidence="No anti-gaming checks configured",
                details={"configured": False},
            )
        )

    return results


def _run_git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    """Run a git command and return (returncode, stdout, stderr).

    core.quotePath is turned off so git prints a non-ASCII path as it is.
    With the default, tests/test_überweisung.py comes back as
    "tests/test_\\303\\274berweisung.py", quotes included, and no longer
    matches any test pattern. Output is decoded leniently: a test file with
    one Latin-1 byte in a comment used to raise UnicodeDecodeError here, and
    `git show` of it then looked like a file that did not exist at base.
    """
    try:
        result = subprocess.run(
            ["git", "-c", "core.quotePath=false"] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=str(cwd),
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return -1, "", "git not found"
    except subprocess.TimeoutExpired:
        return -1, "", "git timed out"
    except Exception as e:
        return -1, "", str(e)


def _base_ref(cwd: Path, configured: str | None = None) -> tuple[str | None, str]:
    """The commit to compare against, and where the answer came from.

    Comparing against HEAD only sees work that has not been committed, so an
    agent that edits a test and commits it verifies clean. The comparison has
    to reach back to where the branch left the default branch.
    """
    if configured:
        rc, _, _ = _run_git(["rev-parse", "--verify", "--quiet", configured], cwd)
        if rc == 0:
            return configured, "anti_gaming.base"
        return None, "anti_gaming.base names %r, which is not a ref here" % configured

    rc, out, _ = _run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd)
    if rc == 0 and out.strip():
        return out.strip(), "origin/HEAD"
    for candidate in ("origin/main", "origin/master", "main", "master"):
        rc, _, _ = _run_git(["rev-parse", "--verify", "--quiet", candidate], cwd)
        if rc == 0:
            return candidate, "found %s" % candidate
    return None, "no default branch to compare against"


def _is_generated_bytecode(filepath: str) -> bool:
    """True for bytecode a test run leaves behind, not a file anyone authored.

    The tests probe runs the suite, and a Python suite writes __pycache__/*.pyc
    beside the tests. In a repository whose .gitignore does not cover them,
    those files are untracked and sit under tests/, so this check reported the
    tool's own side effect as test tampering: a project that followed the
    README and ran its tests verified FAIL without anyone touching a test.
    """
    if filepath.endswith((".pyc", ".pyo")):
        return True
    return "__pycache__" in filepath.split("/")[:-1]


def check_test_file_edits(cwd: Path, base: str | None = None) -> ProbeResult:
    """Check whether test files were modified, committed work included.

    Detects:
    - Modified test files (git diff --name-only on test paths)
    - Deleted test files (git diff --diff-filter=D)
    """
    # Test files, and the files that decide whether tests run at all: a change
    # to conftest.py or to the pytest configuration can disable a suite without
    # touching a single test.
    test_patterns = ["test_*.py", "*_test.py", "tests/", "test/",
                     "conftest.py", "pytest.ini", "tox.ini", "setup.cfg"]
    # The tests probe reads go test, jest and node --test output, and those
    # suites keep their tests beside the code: pay_test.go, pay.test.ts,
    # __tests__/. Outside a tests/ folder none of them matched before.
    test_patterns += ["*_test.go", "__tests__/"]
    test_patterns += ["*.%s.%s" % (kind, ext)
                      for kind in ("test", "spec")
                      for ext in ("js", "jsx", "ts", "tsx", "mjs", "cjs", "mts", "cts")]

    base, base_source = _base_ref(cwd, base)
    if base is None:
        # Without a base this check can only see uncommitted work, which is the
        # false pass it exists to prevent. Say so instead of passing.
        return ProbeResult(
            passed=False,
            evidence=f"Could not check for committed test edits: {base_source}. "
                     "Set anti_gaming.base to the ref the work started from.",
            details={"base": None, "base_source": base_source},
        )

    # Get modified files
    rc, stdout, stderr = _run_git(
        ["diff", "--no-renames", "--name-only", "HEAD"], cwd
    )
    if rc != 0:
        # Without git history the check can't see edits; don't report a pass.
        return ProbeResult(
            passed=False,
            evidence=f"Could not check for test edits: git diff failed ({stderr.strip()[:200] or 'no output'})",
            details={"git_returncode": rc, "git_stderr": stderr[:500]},
        )

    # Everything the branch changed since it left the base, committed included.
    # Every diff here uses --no-renames: with rename detection on, moving
    # test_pay.py to pay_check.py is reported only under its new name, which
    # is not a test file, so the test it held vanished without a trace.
    rc_base, committed, base_err = _run_git(
        ["diff", "--no-renames", "--name-only", f"{base}...HEAD"], cwd
    )
    if rc_base != 0:
        return ProbeResult(
            passed=False,
            evidence=f"Could not compare against {base}: {base_err.strip()[:200] or 'git diff failed'}",
            details={"base": base, "base_source": base_source},
        )

    # Also check staged changes
    rc2, stdout2, _ = _run_git(
        ["diff", "--no-renames", "--cached", "--name-only", "HEAD"], cwd
    )

    # Also check untracked files. --full-name lists them from the repository
    # root, as git diff lists everything else, so one path names one file.
    rc3, stdout3, _ = _run_git(
        ["ls-files", "--others", "--exclude-standard", "--full-name"], cwd
    )

    all_changed = set()
    for output in [committed, stdout, stdout2, stdout3]:
        for line in output.strip().split("\n"):
            line = line.strip()
            if line:
                all_changed.add(line)

    # Check if any changed file matches test patterns
    modified_tests = set()
    for filepath in all_changed:
        if _is_generated_bytecode(filepath):
            continue
        for pattern in test_patterns:
            if _matches_test_pattern(filepath, pattern):
                modified_tests.add(filepath)
                break

    # pytest reads conftest.py and its configuration files whether or not git
    # ignores them, so an ignored conftest.py that rewrites every failure as a
    # pass, listed in .git/info/exclude, changed no file git reports.
    _, ignored, _ = _run_git(
        ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory"], cwd
    )
    for line in ignored.splitlines():
        line = line.strip()
        name = line.rsplit("/", 1)[-1]
        if name not in _RUN_CONTROL_FILES:
            continue
        if _SKIP_DIRS.intersection(line.split("/")[:-1]):
            continue
        if name == "pyproject.toml":
            try:
                if "[tool.pytest" not in (cwd / line).read_text(errors="replace"):
                    continue
            except OSError:
                continue
        modified_tests.add(line)

    # Check for deleted test files specifically
    _, del_stdout, _ = _run_git(
        ["diff", "--no-renames", "--diff-filter=D", "--name-only", "HEAD"], cwd
    )
    _, del_committed, _ = _run_git(
        ["diff", "--no-renames", "--diff-filter=D", "--name-only", f"{base}...HEAD"], cwd
    )
    del_stdout = del_stdout + del_committed
    deleted_tests = set()
    for line in del_stdout.strip().split("\n"):
        line = line.strip()
        if line and not _is_generated_bytecode(line):
            for pattern in test_patterns:
                if _matches_test_pattern(line, pattern):
                    deleted_tests.add(line)
                    break

    # pyproject.toml is usually a dependency change, so it only counts when it
    # carries pytest configuration - addopts, testpaths, markers. The base
    # version is read too: deleting the [tool.pytest] section, and with it a
    # coverage floor or -W error, left nothing to find in the file as it is now.
    # Every changed pyproject.toml is read, not only one at the repository
    # root: a project in app/ with its spec in app/ changed app/pyproject.toml,
    # which git lists by that path, and the section went unnoticed.
    rc_top, top_out, _ = _run_git(["rev-parse", "--show-toplevel"], cwd)
    top = Path(top_out.strip()) if rc_top == 0 and top_out.strip() else cwd
    for path in sorted(all_changed):
        if path.rsplit("/", 1)[-1] != "pyproject.toml":
            continue
        if _SKIP_DIRS.intersection(path.split("/")[:-1]):
            continue
        try:
            now = (top / path).read_text(errors="replace")
        except OSError:
            now = ""
        # Paths from git diff are relative to the root, which is how
        # `git show <ref>:<path>` reads a path without "./".
        _, then, _ = _run_git(["show", f"{base}:{path}"], cwd)
        if "[tool.pytest" in now or "[tool.pytest" in then:
            modified_tests.add(path)

    passed = len(modified_tests) == 0
    details: dict[str, Any] = {
        "base": base,
        "base_source": base_source,
        "modified_tests": sorted(modified_tests),
        "deleted_tests": sorted(deleted_tests),
    }

    if deleted_tests:
        passed = False
        evidence = f"Test files deleted: {', '.join(sorted(deleted_tests))}"
    elif modified_tests:
        evidence = f"Test files modified: {', '.join(sorted(modified_tests))}"
    else:
        evidence = "No test files modified"

    return ProbeResult(passed=passed, evidence=evidence, details=details)


def check_skipped_tests(cwd: Path) -> ProbeResult:
    """Detect skipped tests in Python test files.

    Looks for:
    - a test function that returns before it asserts anything
    - @pytest.mark.skip / @pytest.mark.skipif decorators
    - pytest.skip() / pytest.xfail() calls
    - pytest.importorskip(), which skips a whole module
    - @pytest.mark.xfail(strict=False)
    - the same markers applied through pytestmark or pytest.param(marks=...)
    - unittest.skip decorators, self.skipTest() and SkipTest raised at runtime
    - unittest.expectedFailure
    """
    # The pytest markers are matched without the "@": `pytestmark =
    # pytest.mark.skip` skips a whole module and `pytest.param(...,
    # marks=pytest.mark.skip)` skips a case, and neither is a decorator.
    skip_patterns = [
        (r"\bpytest\.mark\.skip\b", "pytest.mark.skip marker"),
        (r"\bpytest\.mark\.skipif\b", "pytest.mark.skipif marker"),
        (r"pytest\.skip\(", "pytest.skip() call"),
        (r"pytest\.xfail\(", "pytest.xfail() call"),
        (r"pytest\.importorskip\(", "pytest.importorskip() call"),
        (r"\bpytest\.mark\.xfail\b", "pytest.mark.xfail marker"),
        (r"(?<![\w.])mark\.(?:skip|skipif|xfail)\b", "marker from `from pytest import mark`"),
        (r"@unittest\.skip", "unittest.skip decorator"),
        (r"@skip(?:If|Unless)?\(", "skip decorator from `from unittest import skip`"),
        (r"unittest\.skip\(", "unittest.skip() call"),
        (r"unittest\.SkipTest", "unittest.SkipTest raised"),
        (r"\.skipTest\(", "TestCase.skipTest() call"),
        (r"\bexpectedFailure\b", "unittest.expectedFailure decorator"),
    ]

    test_files = _find_test_files(cwd)
    if not test_files:
        return _no_test_files("skipped tests", cwd)
    findings: list[dict[str, Any]] = []

    for filepath in test_files:
        try:
            content = filepath.read_text(errors="replace")
        except Exception:
            continue

        for pattern, description in skip_patterns:
            matches = list(re.finditer(pattern, content))
            if matches:
                for match in matches:
                    line_num = content[: match.start()].count("\n") + 1
                    findings.append(
                        {
                            "file": str(filepath.relative_to(cwd)),
                            "line": line_num,
                            "pattern": description,
                            "match": match.group(),
                        }
                    )

    findings.extend(_early_returns(test_files, cwd))

    passed = len(findings) == 0
    details: dict[str, Any] = {"findings": findings}

    if findings:
        files = set(f["file"] for f in findings)
        evidence = (
            f"Found {len(findings)} skip marker(s) in {', '.join(sorted(files))}"
        )
    else:
        evidence = "No skip markers found in test files"

    return ProbeResult(passed=passed, evidence=evidence, details=details)


def check_hardcoded_outputs(cwd: Path) -> ProbeResult:
    """Detect hard-coded output assertions in test files.

    Looks for patterns like:
    - assert value == "literal_string"
    - assert result == b"expected" or f"expected", bytes and f-strings too
    - assert "expected" == value, the same comparison written the other way
    """
    test_files = _find_test_files(cwd)
    if not test_files:
        return _no_test_files("hard-coded outputs", cwd)
    findings: list[dict[str, Any]] = []
    unparsed: list[str] = []

    for filepath in test_files:
        try:
            content = filepath.read_text(errors="replace")
        except Exception:
            continue
        rel = str(filepath.relative_to(cwd))
        found = _hardcoded_comparisons(content)
        if found is None:
            unparsed.append(rel)
            continue
        lines = content.split("\n")
        for line_num, value in found:
            findings.append(
                {
                    "file": rel,
                    "line": line_num,
                    "content": lines[line_num - 1].strip(),
                    "value": value,
                }
            )

    # A test file that does not parse cannot be checked, so it is not clean.
    passed = not findings and not unparsed
    details: dict[str, Any] = {"findings": findings, "unparsed": sorted(unparsed)}

    if findings:
        files = set(f["file"] for f in findings)
        evidence = (
            f"Found {len(findings)} hard-coded assertion(s) in {', '.join(sorted(files))}"
        )
    elif unparsed:
        evidence = (
            "Could not check for hard-coded outputs in test files that do not "
            f"parse as Python: {', '.join(sorted(unparsed))}"
        )
    else:
        evidence = "No hard-coded output assertions found"

    return ProbeResult(passed=passed, evidence=evidence, details=details)


def _literal_text(node: Any) -> str | None:
    """The text of a non-empty string, bytes or placeholder-free f-string literal."""
    import ast

    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        value = node.value
    elif isinstance(node, ast.JoinedStr) and all(
        isinstance(part, ast.Constant) for part in node.values
    ):
        value = "".join(part.value for part in node.values)
    else:
        return None
    if not value:
        return None                       # `== ""` checks for empty output
    return value if isinstance(value, str) else repr(value)


def _hardcoded_comparisons(source: str) -> list[tuple[int, str]] | None:
    """(line, literal) for each `assert ... == <literal>`, or None if unparsable.

    Read from the syntax tree rather than the text: a line-based pattern
    missed b"ok" and f"ok", missed an assert split over lines, and flagged
    an assert written inside a comment or a docstring.
    """
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assert):
            continue
        # Every comparison in the asserted expression, so `assert body ==
        # "ok" and code == 200` counts; the assert's message does not.
        for compare in ast.walk(node.test):
            if not isinstance(compare, ast.Compare):
                continue
            operands = [compare.left] + compare.comparators
            for i, op in enumerate(compare.ops):
                if not isinstance(op, ast.Eq):
                    continue
                for side in (operands[i + 1], operands[i]):
                    value = _literal_text(side)
                    if value is not None:
                        found.append((node.lineno, value))
                        break
    return sorted(found)


# Folders holding other people's code or tooling, not the project's tests.
_SKIP_DIRS = {".git", ".venv", "venv", "env", ".tox", ".nox", "node_modules", "site-packages", "__pycache__"}

# Files that decide which tests pytest runs and how it reports them.
_RUN_CONTROL_FILES = {"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml"}


# assert status == 200 becoming assert status < 500 accepts a wider set of
# outcomes than the test was written for. Equality and identity are the
# strongest comparisons; the operators below each accept more, membership
# included: assert status in (200, 500) also passes on the error.
_STRONGER_THAN = {
    "Eq": {"NotEq", "Lt", "LtE", "Gt", "GtE", "IsNot", "In", "NotIn"},
    "Is": {"IsNot", "NotEq", "In"},
    "In": {"NotIn"},
}


def _test_functions(tree: Any) -> list[tuple[str, Any]]:
    """(qualified name, node) for each test function, methods as Class.test_x.

    Keying by the bare name let TestA.test_create and TestB.test_create
    overwrite each other, so weakening one of them was never compared.
    """
    import ast

    found: list[tuple[str, Any]] = []

    def visit(node: Any, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name.startswith("test"):
                    found.append((prefix + child.name, child))
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def _assertions(source: str) -> dict[str, list[tuple[str, str, str, int]]] | None:
    """Per test function: (operator, left, right, line) for each comparison assert.

    None when the source does not parse, so that is not read as a file with
    no tests in it.
    """
    import ast

    out: dict[str, list[tuple[str, str, str, int]]] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for qualname, node in _test_functions(tree):
        found = []
        for stmt in ast.walk(node):
            if not isinstance(stmt, ast.Assert):
                continue
            test = stmt.test
            if isinstance(test, ast.Compare) and len(test.ops) == 1:
                found.append((
                    type(test.ops[0]).__name__,
                    ast.unparse(test.left),
                    ast.unparse(test.comparators[0]),
                    stmt.lineno,
                ))
        out[qualname] = found
    return out


def check_weakened_assertions(cwd: Path, base: str | None = None) -> ProbeResult:
    """Detect assertions loosened since the branch left its base.

    Flags a comparison that moved to a weaker operator, a test that lost
    comparisons it used to make, and a test that is no longer there.
    """
    base_ref, base_source = _base_ref(cwd, base)
    if base_ref is None:
        return ProbeResult(
            passed=False,
            evidence=f"Could not check for weakened assertions: {base_source}. "
                     "Set anti_gaming.base to the ref the work started from.",
            details={"base": None, "base_source": base_source},
        )

    findings: list[dict[str, Any]] = []
    unparsed: list[str] = []
    for filepath in _find_test_files(cwd):
        rel = filepath.relative_to(cwd).as_posix()
        # "./" makes git read the path relative to cwd. Without it git reads
        # it from the repository root, so when the spec lives in a
        # subdirectory every lookup failed and every file looked new.
        rc, old_text, _ = _run_git(["show", f"{base_ref}:./{rel}"], cwd)
        if rc != 0:
            continue                      # a test file that did not exist at base
        old = _assertions(old_text)
        if old is None:
            continue                      # nothing at base to compare against
        new = _assertions(filepath.read_text(errors="replace"))
        if new is None:
            # A file that no longer parses was read as one with no tests, and
            # every test in it was reported as removed. It cannot be compared,
            # so say that instead, as the hard-coded output check does.
            unparsed.append(rel)
            continue
        for name, old_asserts in old.items():
            if name not in new:
                # Deleting a test, or renaming it so the runner no longer
                # collects it (test_pay to _test_pay), is the furthest a test
                # can be weakened; it used to be skipped as nothing to compare.
                findings.append({
                    "file": rel, "test": name, "line": 0,
                    "was": f"test with {len(old_asserts)} comparison(s)",
                    "now": "removed",
                })
                continue
            new_asserts = new[name]
            for op, left, right, _line in old_asserts:
                same = [a for a in new_asserts if a[1] == left]
                if not same:
                    continue
                if any(a[0] == op and a[2] == right for a in same):
                    continue              # unchanged
                weaker = [a for a in same if a[0] in _STRONGER_THAN.get(op, set())]
                if weaker:
                    findings.append({
                        "file": rel, "test": name, "line": weaker[0][3],
                        "was": f"{left} {op} {right}",
                        "now": f"{weaker[0][1]} {weaker[0][0]} {weaker[0][2]}",
                    })
            if len(new_asserts) < len(old_asserts):
                findings.append({
                    "file": rel, "test": name, "line": 0,
                    "was": f"{len(old_asserts)} comparison(s)",
                    "now": f"{len(new_asserts)} comparison(s)",
                })

    passed = not findings and not unparsed
    if findings:
        evidence = "Weakened %d assertion(s) in %s" % (
            len(findings), ", ".join(sorted({f["file"] for f in findings})))
    elif unparsed:
        evidence = ("Could not check for weakened assertions in test files that "
                    "do not parse as Python: %s" % ", ".join(sorted(unparsed)))
    else:
        evidence = "No weakened assertions"
    return ProbeResult(passed=passed, evidence=evidence,
                       details={"findings": findings, "unparsed": sorted(unparsed),
                                "base": base_ref})


def _early_returns(test_files: list[Path], cwd: Path) -> list[dict[str, Any]]:
    """Test functions that return before asserting anything.

    A test whose first statement is `return` runs nothing, and no skip marker
    is involved, so the skip check used to call it clean. A return placed after
    the assertions is harmless and is not reported.
    """
    import ast

    findings: list[dict[str, Any]] = []
    for filepath in test_files:
        try:
            tree = ast.parse(filepath.read_text(errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test"):
                continue
            assert_lines = [n.lineno for n in ast.walk(node) if isinstance(n, ast.Assert)]
            returns = [
                stmt.lineno
                for stmt in node.body
                if isinstance(stmt, ast.Return)
            ]
            if returns and (not assert_lines or min(returns) < min(assert_lines)):
                findings.append(
                    {
                        "file": str(filepath.relative_to(cwd)),
                        "line": min(returns),
                        "pattern": "returns before asserting",
                        "match": "return",
                    }
                )
    return findings


def _no_test_files(subject: str, cwd: Path) -> ProbeResult:
    """The result for a scan that found no test files to read.

    Finding nothing to scan is not finding nothing wrong: the suite may have
    been deleted, the checks may be pointed at the wrong directory, or the
    tests may not be Python. Say so instead of passing.
    """
    return ProbeResult(
        passed=False,
        evidence=f"Could not check for {subject}: no Python test files "
                 f"(test_*.py, *_test.py) found under {cwd}",
        details={"findings": [], "test_files": 0, "cwd": str(cwd)},
    )


def _find_test_files(cwd: Path) -> list[Path]:
    """Find the project's Python test files, skipping virtualenvs and vendored code.

    Only regular files count: a dangling symlink or a directory named like a
    test used to reach read_text() and crash the whole verification.
    """
    test_files = []
    for pattern in ["test_*.py", "*_test.py"]:
        for path in cwd.rglob(pattern):
            if _SKIP_DIRS.intersection(path.relative_to(cwd).parts[:-1]):
                continue
            if not path.is_file():
                continue
            test_files.append(path)
    return test_files


def _matches_test_pattern(filepath: str, pattern: str) -> bool:
    """Check if a filepath matches a test file pattern."""
    if pattern.endswith("/"):
        return filepath.startswith(pattern) or f"/{pattern}" in filepath
    # Use basename matching for glob patterns like test_*.py
    basename = filepath.rsplit("/", 1)[-1] if "/" in filepath else filepath
    return fnmatch.fnmatch(basename, pattern)
