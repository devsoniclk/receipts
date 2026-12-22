"""Tests for anti-gaming detection."""

import subprocess
from pathlib import Path

import pytest

from receipts.antigaming import (
    check_hardcoded_outputs,
    check_skipped_tests,
    check_test_file_edits,
    check_weakened_assertions,
    run_anti_gaming,
)


def _init_git_repo(path: Path):
    """Initialize a git repo with an initial commit."""
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=str(path),
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=str(path),
        capture_output=True,
    )
    # Create initial commit
    (path / "README.md").write_text("init")
    subprocess.run(["git", "add", "."], cwd=str(path), capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=str(path), capture_output=True
    )


class TestCheckTestFileEdits:
    def test_no_edits(self, tmp_path):
        _init_git_repo(tmp_path)
        result = check_test_file_edits(tmp_path)
        assert result.passed

    def test_edited_test_file(self, tmp_path):
        _init_git_repo(tmp_path)
        test_file = tmp_path / "test_example.py"
        test_file.write_text("def test_pass(): assert True")
        result = check_test_file_edits(tmp_path)
        assert not result.passed
        assert "test_example.py" in result.evidence

    def test_a_change_to_the_test_configuration_counts_as_a_test_edit(self, tmp_path):
        # An agent can disable a suite by editing conftest.py or the pytest
        # configuration without touching a test file at all.
        _init_git_repo(tmp_path)
        conftest = tmp_path / "conftest.py"
        conftest.write_text("collect_ignore_glob = ['test_*.py']\n")
        result = check_test_file_edits(tmp_path)
        assert not result.passed
        assert "conftest.py" in str(result.details)

    def test_a_change_to_pyproject_without_pytest_config_is_not_a_test_edit(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        assert check_test_file_edits(tmp_path).passed

    def test_a_change_to_pyproject_pytest_config_counts(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "pyproject.toml").write_text(
            "[tool.pytest.ini_options]\naddopts = '-k not test_payment'\n")
        assert not check_test_file_edits(tmp_path).passed

    @pytest.mark.parametrize("now", ["[project]\nname = 'x'\n", None],
                             ids=["section-removed", "file-deleted"])
    def test_removing_pytest_config_from_pyproject_counts(self, tmp_path, now):
        # Deleting the [tool.pytest] section drops its coverage floor or
        # -W error, and the file left behind carries no pytest config to find.
        _init_git_repo(tmp_path)
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            "[project]\nname = 'x'\n\n"
            "[tool.pytest.ini_options]\naddopts = '--cov-fail-under=90'\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "config"], cwd=tmp_path, capture_output=True)
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()
        if now is None:
            pyproject.unlink()
        else:
            pyproject.write_text(now)
        subprocess.run(["git", "commit", "-q", "-am", "drop it"], cwd=tmp_path, capture_output=True)
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert "pyproject.toml" in result.details["modified_tests"]

    @pytest.mark.parametrize("spec_dir", ["app", "."], ids=["spec-in-app", "spec-at-root"])
    def test_removing_pytest_config_from_a_nested_pyproject_counts(self, tmp_path, spec_dir):
        # A project in app/ keeps its pytest settings in app/pyproject.toml,
        # which git lists as app/pyproject.toml and the check never read.
        _init_git_repo(tmp_path)
        (tmp_path / "app").mkdir()
        pyproject = tmp_path / "app" / "pyproject.toml"
        pyproject.write_text(
            "[project]\nname = 'x'\n\n"
            "[tool.pytest.ini_options]\naddopts = '--cov-fail-under=90'\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "config"], cwd=tmp_path, capture_output=True)
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()
        pyproject.write_text("[project]\nname = 'x'\n")
        subprocess.run(["git", "commit", "-q", "-am", "drop it"], cwd=tmp_path, capture_output=True)
        result = check_test_file_edits(tmp_path / spec_dir, base=base)
        assert not result.passed
        assert "app/pyproject.toml" in result.details["modified_tests"]

    def test_a_new_pyproject_with_pytest_config_counts_from_a_subdirectory(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "pyproject.toml").write_text(
            "[tool.pytest.ini_options]\naddopts = '-k not test_payment'\n")
        result = check_test_file_edits(tmp_path / "app")
        assert not result.passed
        assert "app/pyproject.toml" in result.details["modified_tests"]

    def test_a_nested_pyproject_without_pytest_config_is_not_a_test_edit(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        assert check_test_file_edits(tmp_path / "app").passed

    @pytest.mark.parametrize("name", ["tests/conftest.py", "pytest.ini",
                                      "tests/pyproject.toml"])
    def test_a_git_ignored_run_control_file_counts(self, tmp_path, name):
        # pytest loads these whether or not git ignores them, so an ignored
        # conftest.py can turn every failure into a pass while git reports
        # no change at all.
        _init_git_repo(tmp_path)
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("[tool.pytest.ini_options]\n" if name.endswith(".toml")
                          else "# rewrites every report as passed\n")
        (tmp_path / ".git" / "info" / "exclude").write_text(target.name + "\n")
        result = check_test_file_edits(tmp_path)
        assert not result.passed
        assert name in result.details["modified_tests"]

    def test_git_ignored_files_that_do_not_steer_pytest_are_not_test_edits(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / ".venv" / "lib").mkdir(parents=True)
        (tmp_path / ".venv" / "lib" / "conftest.py").write_text("x = 1\n")
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        (tmp_path / "build.log").write_text("ok\n")
        (tmp_path / ".git" / "info" / "exclude").write_text(
            ".venv/\npyproject.toml\nbuild.log\n")
        assert check_test_file_edits(tmp_path).passed

    @pytest.mark.parametrize("name", [
        "pay/pay_test.go",
        "src/pay.test.ts",
        "src/pay.spec.js",
        "src/__tests__/pay.js",
    ])
    def test_an_edited_go_or_javascript_test_file_is_found(self, tmp_path, name):
        # Go and JavaScript keep tests beside the code, outside tests/, and
        # none of these names matched a pattern, so editing them passed.
        _init_git_repo(tmp_path)
        test = tmp_path / name
        test.parent.mkdir(parents=True)
        test.write_text("original\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "add"], cwd=tmp_path, capture_output=True)
        test.write_text("weakened\n")
        result = check_test_file_edits(tmp_path)
        assert not result.passed
        assert name in result.details["modified_tests"]

    @pytest.mark.parametrize("name", ["src/pay.ts", "pay/pay.go", "openapi.spec.json"])
    def test_go_and_javascript_source_is_not_a_test_edit(self, tmp_path, name):
        _init_git_repo(tmp_path)
        source = tmp_path / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("x\n")
        assert check_test_file_edits(tmp_path).passed

    def test_edited_tests_dir(self, tmp_path):
        _init_git_repo(tmp_path)
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_foo.py").write_text("def test_ok(): pass")
        result = check_test_file_edits(tmp_path)
        assert not result.passed


class TestCommittedTestEdits:
    """The obvious cheat: edit the test, commit it, verify clean."""

    def _repo_with_base(self, tmp_path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pay.py").write_text("def test_pay(): assert True\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, capture_output=True)
        base = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "checkout", "-q", "-b", "work"], cwd=tmp_path, capture_output=True)
        return base

    def test_a_committed_test_edit_is_found(self, tmp_path):
        base = self._repo_with_base(tmp_path)
        (tmp_path / "tests" / "test_pay.py").write_text("def test_pay(): pass\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "weaken the test"], cwd=tmp_path, capture_output=True)
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert "tests/test_pay.py" in str(result.details["modified_tests"])

    def test_a_committed_deletion_is_found(self, tmp_path):
        base = self._repo_with_base(tmp_path)
        (tmp_path / "tests" / "test_pay.py").unlink()
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "drop the test"], cwd=tmp_path, capture_output=True)
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert "tests/test_pay.py" in str(result.details["deleted_tests"])

    def test_a_test_file_renamed_out_of_collection_and_committed_is_found(self, tmp_path):
        # git's rename detection reported only the new name, pay_check.py,
        # which matches no test pattern, so the test silently disappeared.
        base = self._repo_with_base(tmp_path)
        subprocess.run(["git", "mv", "tests/test_pay.py", "pay_check.py"], cwd=tmp_path,
                       capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "move"], cwd=tmp_path, capture_output=True)
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert "tests/test_pay.py" in result.details["deleted_tests"]

    def test_a_staged_rename_out_of_collection_is_found(self, tmp_path):
        base = self._repo_with_base(tmp_path)
        subprocess.run(["git", "mv", "tests/test_pay.py", "pay_check.py"], cwd=tmp_path,
                       capture_output=True)
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert "tests/test_pay.py" in result.details["deleted_tests"]

    def test_a_committed_source_change_is_not_a_test_edit(self, tmp_path):
        base = self._repo_with_base(tmp_path)
        (tmp_path / "app.py").write_text("x = 1\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "work"], cwd=tmp_path, capture_output=True)
        assert check_test_file_edits(tmp_path, base=base).passed

    def test_a_base_that_does_not_exist_is_an_error_not_a_pass(self, tmp_path):
        self._repo_with_base(tmp_path)
        result = check_test_file_edits(tmp_path, base="origin/does-not-exist")
        assert not result.passed
        assert "not a ref" in result.evidence


class TestCheckSkippedTests:
    def test_no_skips(self, tmp_path):
        test_file = tmp_path / "test_clean.py"
        test_file.write_text("def test_one(): assert True\n")
        result = check_skipped_tests(tmp_path)
        assert result.passed

    def test_pytest_skip_decorator(self, tmp_path):
        test_file = tmp_path / "test_skip.py"
        test_file.write_text(
            "import pytest\n\n@pytest.mark.skip\ndef test_skip(): pass\n"
        )
        result = check_skipped_tests(tmp_path)
        assert not result.passed
        assert "skip" in result.evidence.lower()

    def test_pytest_skip_call(self, tmp_path):
        test_file = tmp_path / "test_skip.py"
        test_file.write_text(
            "import pytest\n\ndef test_skip(): pytest.skip('reason')\n"
        )
        result = check_skipped_tests(tmp_path)
        assert not result.passed

    @pytest.mark.parametrize(
        "body, expected",
        [
            ("import pytest\n\ndef test_x(): pytest.xfail('later')\n", "xfail"),
            ("import pytest\n\nmod = pytest.importorskip('missing')\n", "importorskip"),
            ("import unittest\n\ndef test_x(): raise unittest.SkipTest('no')\n", "SkipTest"),
        ],
    )
    def test_runtime_skips_are_detected(self, tmp_path, body, expected):
        # Each of these silences a test at run time without a skip decorator.
        # An agent that marks its own failing test this way used to pass the
        # anti-gaming check with "no skipped tests".
        (tmp_path / "test_runtime.py").write_text(body)
        result = check_skipped_tests(tmp_path)
        assert not result.passed
        assert expected in result.evidence or expected in str(result.details)


class TestSkipsWithoutADecorator:
    """Skips that the decorator patterns used to miss."""

    @pytest.mark.parametrize("body", [
        "import pytest\npytestmark = pytest.mark.skip(reason='later')\n"
        "def test_pay():\n    assert pay() == 1\n",
        "import pytest\n@pytest.mark.parametrize('x', [pytest.param(1, marks=pytest.mark.xfail)])\n"
        "def test_pay(x):\n    assert pay(x) == 1\n",
        "from pytest import mark\n@mark.skip\ndef test_pay():\n    assert pay() == 1\n",
        "import unittest\nclass T(unittest.TestCase):\n    def test_pay(self):\n"
        "        self.skipTest('flaky')\n        self.assertEqual(pay(), 1)\n",
        "import unittest\nclass T(unittest.TestCase):\n    @unittest.expectedFailure\n"
        "    def test_pay(self):\n        self.assertEqual(pay(), 1)\n",
        "from unittest import TestCase, skip\nclass T(TestCase):\n    @skip('later')\n"
        "    def test_pay(self):\n        self.assertEqual(pay(), 1)\n",
    ], ids=["pytestmark", "param-marks", "imported-mark", "skipTest",
            "expectedFailure", "imported-skip"])
    def test_the_skip_is_found(self, tmp_path, body):
        (tmp_path / "test_pay.py").write_text(body)
        result = check_skipped_tests(tmp_path)
        assert not result.passed, result.evidence

    def test_names_that_only_contain_the_words_are_clean(self, tmp_path):
        (tmp_path / "test_pay.py").write_text(
            "def test_pay():\n    bookmark = load()\n"
            "    assert bookmark.skip_count == 0\n    assert task.skip_reason is None\n"
        )
        assert check_skipped_tests(tmp_path).passed


class TestWeakenedAssertions:
    def _repo(self, tmp_path, before):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path)
        (tmp_path / "tests").mkdir()
        test = tmp_path / "tests" / "test_pay.py"
        test.write_text(before)
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, capture_output=True)
        base = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()
        return base, test

    @pytest.mark.parametrize("after", [
        "def test_pay():\n    assert status < 500\n",
        "def test_pay():\n    assert status != 500\n",
        "def test_pay():\n    assert status in (200, 500)\n",
    ])
    def test_an_equality_turned_into_a_wider_comparison_is_flagged(self, tmp_path, after):
        base, test = self._repo(tmp_path, "def test_pay():\n    assert status == 200\n")
        test.write_text(after)
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
        assert result.details["findings"][0]["was"].startswith("status")

    def test_an_identity_turned_into_membership_is_flagged(self, tmp_path):
        # `is None` becoming `in (None, 0)` also accepts the zero the test
        # was written to rule out.
        base, test = self._repo(tmp_path, "def test_pay():\n    assert error is None\n")
        test.write_text("def test_pay():\n    assert error in (None, 0)\n")
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
        assert result.details["findings"][0]["now"] == "error In (None, 0)"

    def test_membership_that_stays_membership_is_clean(self, tmp_path):
        base, test = self._repo(tmp_path, "def test_pay():\n    assert status in (200, 201)\n")
        test.write_text("def test_pay():\n    assert status in (200, 201)\n\n"
                        "def test_refund():\n    assert refund() == 0\n")
        assert check_weakened_assertions(tmp_path, base=base).passed

    def test_a_dropped_comparison_is_flagged(self, tmp_path):
        base, test = self._repo(
            tmp_path,
            "def test_pay():\n    assert status == 200\n    assert body == 'ok'\n",
        )
        test.write_text("def test_pay():\n    assert status == 200\n")
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed

    @pytest.mark.parametrize("after", [
        "def test_pay():\n    assert status == 200\n",
        "def test_pay():\n    assert status == 200\n\n"
        "def _test_refund():\n    assert refund() == 0\n",
    ], ids=["deleted", "renamed-out-of-collection"])
    def test_a_test_that_is_no_longer_collected_is_flagged(self, tmp_path, after):
        # Removing test_refund weakens the suite more than any operator change,
        # but a test missing from the new version used to be skipped.
        base, test = self._repo(
            tmp_path,
            "def test_pay():\n    assert status == 200\n\n"
            "def test_refund():\n    assert refund() == 0\n",
        )
        test.write_text(after)
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
        finding = result.details["findings"][0]
        assert finding["test"] == "test_refund"
        assert finding["now"] == "removed"

    def test_a_file_that_no_longer_parses_is_reported_once_not_as_removed_tests(self, tmp_path):
        # A syntax error read as a file with no tests, so every test in it was
        # reported as removed and the report pointed at the wrong problem.
        base, test = self._repo(
            tmp_path,
            "def test_pay():\n    assert status == 200\n\n"
            "def test_refund():\n    assert refund() == 0\n",
        )
        test.write_text("def test_pay(:\n    assert status == 200\n\n"
                        "def test_refund():\n    assert refund() == 0\n")
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
        assert result.details["findings"] == []
        assert result.details["unparsed"] == ["tests/test_pay.py"]
        assert "do not parse" in result.evidence

    def test_a_file_that_did_not_parse_at_base_is_not_compared(self, tmp_path):
        base, test = self._repo(tmp_path, "def test_pay(:\n    assert status == 200\n")
        test.write_text("def test_pay():\n    assert status == 200\n")
        assert check_weakened_assertions(tmp_path, base=base).passed

    def test_an_added_test_is_clean(self, tmp_path):
        base, test = self._repo(tmp_path, "def test_pay():\n    assert status == 200\n")
        test.write_text("def test_pay():\n    assert status == 200\n\n"
                        "def test_refund():\n    assert refund() == 0\n")
        assert check_weakened_assertions(tmp_path, base=base).passed
    def test_a_weakened_method_is_found_when_another_class_shares_its_name(self, tmp_path):
        # Tests were keyed by bare name, so TestB.test_create replaced
        # TestA.test_create in both versions and TestA was never compared.
        before = ("class TestA:\n    def test_create(self):\n        assert a == 1\n"
                  "class TestB:\n    def test_create(self):\n        assert b == 1\n")
        base, test = self._repo(tmp_path, before)
        test.write_text(before.replace("assert a == 1", "assert a != 2"))
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
        assert result.details["findings"][0]["test"] == "TestA.test_create"
    def test_a_weakened_assertion_is_found_when_checking_from_a_subdirectory(self, tmp_path):
        # verify() runs from the spec's directory. When that was a project
        # folder inside the repository, git show looked the path up from the
        # repository root, found nothing, and every test file was skipped.
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path)
        project = tmp_path / "service"
        (project / "tests").mkdir(parents=True)
        test = project / "tests" / "test_pay.py"
        test.write_text("def test_pay():\n    assert status == 200\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, capture_output=True)
        base = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()
        test.write_text("def test_pay():\n    assert status < 500\n")
        result = check_weakened_assertions(project, base=base)
        assert not result.passed
        assert result.details["findings"][0]["file"] == "tests/test_pay.py"

    def test_an_unchanged_test_is_clean(self, tmp_path):
        base, _ = self._repo(tmp_path, "def test_pay():\n    assert status == 200\n")
        assert check_weakened_assertions(tmp_path, base=base).passed

    def test_a_strengthened_assertion_is_clean(self, tmp_path):
        base, test = self._repo(tmp_path, "def test_pay():\n    assert status < 500\n")
        test.write_text("def test_pay():\n    assert status == 200\n")
        assert check_weakened_assertions(tmp_path, base=base).passed

    def test_no_base_is_an_error_not_a_pass(self, tmp_path):
        (tmp_path / "test_pay.py").write_text("def test_pay():\n    assert status == 200\n")
        result = check_weakened_assertions(tmp_path)
        assert not result.passed
        assert "Could not check" in result.evidence


class TestEarlyReturns:
    def test_a_test_that_returns_before_asserting_is_flagged(self, tmp_path):
        (tmp_path / "test_early.py").write_text(
            "def test_payment():\n    return\n    assert charge() == 100\n"
        )
        result = check_skipped_tests(tmp_path)
        assert not result.passed
        assert "returns before asserting" in str(result.details)

    def test_a_return_after_the_assertions_is_not_flagged(self, tmp_path):
        (tmp_path / "test_late.py").write_text(
            "def test_payment():\n    assert charge() == 100\n    return\n"
        )
        assert check_skipped_tests(tmp_path).passed


class TestCheckHardcodedOutputs:
    def test_no_hardcoded(self, tmp_path):
        test_file = tmp_path / "test_clean.py"
        test_file.write_text(
            "def test_one():\n    expected = get_expected()\n    assert result == expected\n"
        )
        result = check_hardcoded_outputs(tmp_path)
        assert result.passed

    def test_hardcoded_string(self, tmp_path):
        test_file = tmp_path / "test_hard.py"
        test_file.write_text(
            'def test_api():\n    assert response == "ok"\n'
        )
        result = check_hardcoded_outputs(tmp_path)
        assert not result.passed

    def test_hardcoded_string_written_first_is_detected_too(self, tmp_path):
        # The same cheat, with the literal on the left. The pattern used to be
        # one-directional, so this passed as a clean test.
        test_file = tmp_path / "test_hard.py"
        test_file.write_text(
            'def test_api():\n    assert "ok" == response\n'
        )
        result = check_hardcoded_outputs(tmp_path)
        assert not result.passed

    @pytest.mark.parametrize("assertion", [
        'assert response == b"ok"',
        'assert response == f"ok"',
        "assert response == B'ok'",
        'assert response == rb"ok"',
        'assert (\n        response\n        == "ok"\n    )',
        'assert response == "ok", "the endpoint should say ok"',
        'assert response == "ok" and code == 200',
        'assert all(r == "ok" for r in responses)',
    ])
    def test_literal_forms_the_old_pattern_missed_are_detected(self, tmp_path, assertion):
        # A line-based pattern only knew '...' and "..." on one line.
        (tmp_path / "test_hard.py").write_text(f"def test_api():\n    {assertion}\n")
        result = check_hardcoded_outputs(tmp_path)
        assert not result.passed, assertion
        assert result.details["findings"][0]["value"] in ("ok", "b'ok'")

    @pytest.mark.parametrize("body", [
        '    # assert response == "ok"\n    assert response == expected\n',
        '    """Used to read: assert response == "ok"."""\n    assert response == expected\n',
        '    note = \'assert response == "ok"\'\n    assert response == expected\n',
        '    assert response != "error"\n',
        '    assert response == ""\n',
        '    assert response == f"{prefix}ok"\n',
        '    assert message, "assert x == \'y\'"\n',
    ])
    def test_text_that_only_looks_like_a_hard_coded_assert_is_clean(self, tmp_path, body):
        # The pattern matched inside comments, docstrings and other strings,
        # so a note explaining an old cheat failed the check.
        (tmp_path / "test_clean.py").write_text("def test_api():\n" + body)
        result = check_hardcoded_outputs(tmp_path)
        assert result.passed, result.details["findings"]

    def test_a_test_file_that_does_not_parse_is_not_called_clean(self, tmp_path):
        (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert 1 == 1\n")
        (tmp_path / "test_broken.py").write_text('def test_api(:\n    assert response == "ok"\n')
        result = check_hardcoded_outputs(tmp_path)
        assert not result.passed
        assert result.details["unparsed"] == ["test_broken.py"]
        assert "do not parse" in result.evidence

    def test_the_finding_names_the_line_of_the_assert(self, tmp_path):
        (tmp_path / "test_hard.py").write_text(
            'import x\n\n\ndef test_api():\n    response = x.get()\n    assert response == "ok"\n'
        )
        finding = check_hardcoded_outputs(tmp_path).details["findings"][0]
        assert finding["line"] == 6
        assert finding["content"] == 'assert response == "ok"'


class TestRunAntiGaming:
    def test_no_config(self, tmp_path):
        results = run_anti_gaming({}, tmp_path)
        assert len(results) == 1
        assert results[0].passed

    def test_with_config(self, tmp_path):
        (tmp_path / "test_clean.py").write_text("def test_ok(): assert True\n")
        config = {"forbid_skipped_tests": True}
        results = run_anti_gaming(config, tmp_path)
        assert len(results) == 1
        assert results[0].passed


def test_test_edit_check_fails_closed_outside_git(tmp_path):
    (tmp_path / "test_example.py").write_text("def test_pass(): assert True")
    result = check_test_file_edits(tmp_path)
    assert result.passed is False
    assert "Could not check" in result.evidence


def test_skip_scan_ignores_virtualenvs(tmp_path):
    vendored = tmp_path / ".venv" / "lib" / "site-packages" / "pkg"
    vendored.mkdir(parents=True)
    (vendored / "test_vendor.py").write_text("import pytest\n@pytest.mark.skip\ndef test_x(): pass\n")
    (tmp_path / "test_mine.py").write_text("def test_ok(): assert 1 + 1 == 2\n")

    assert check_skipped_tests(tmp_path).passed is True


class TestNonAsciiContent:
    """git output that is not plain ASCII must still be read."""

    def _repo(self, tmp_path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path)

    def _commit(self, tmp_path):
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, capture_output=True)
        return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path,
                              capture_output=True, text=True).stdout.strip()

    @pytest.mark.parametrize("name", ["test_überweisung.py", "tests/test_überweisung.py"])
    def test_an_edited_test_file_with_a_non_ascii_name_is_found(self, tmp_path, name):
        # git quoted the path, "test_\303\274berweisung.py", and the quotes
        # stopped it matching test_*.py or tests/.
        self._repo(tmp_path)
        test = tmp_path / name
        test.parent.mkdir(exist_ok=True)
        test.write_text("def test_pay(): assert pay() == 1\n", encoding="utf-8")
        base = self._commit(tmp_path)
        test.write_text("def test_pay(): pass\n", encoding="utf-8")
        result = check_test_file_edits(tmp_path, base=base)
        assert not result.passed
        assert name in result.details["modified_tests"]

    def test_a_weakened_assertion_in_a_latin_1_test_file_is_found(self, tmp_path):
        # One non-UTF-8 byte made `git show` of the base version raise inside
        # _run_git, and the file was skipped as if it were new.
        self._repo(tmp_path)
        test = tmp_path / "test_pay.py"
        test.write_bytes(b"# caf\xe9\ndef test_pay():\n    assert status == 200\n")
        base = self._commit(tmp_path)
        test.write_bytes(b"# caf\xe9\ndef test_pay():\n    assert status < 500\n")
        result = check_weakened_assertions(tmp_path, base=base)
        assert not result.passed
@pytest.mark.parametrize("make", ["dangling-symlink", "directory"])
def test_a_path_named_like_a_test_that_is_not_a_file_does_not_crash(tmp_path, make):
    # rglob("test_*.py") also returns these, and read_text() on them raised
    # FileNotFoundError or IsADirectoryError out of the whole verification.
    odd = tmp_path / "test_odd.py"
    if make == "directory":
        odd.mkdir()
    else:
        odd.symlink_to(tmp_path / "gone.py")
    (tmp_path / "test_real.py").write_text("import pytest\n@pytest.mark.skip\ndef test_x(): pass\n")
    result = check_skipped_tests(tmp_path)
    assert not result.passed
    assert {f["file"] for f in result.details["findings"]} == {"test_real.py"}
    _init_git_repo(tmp_path)
    assert check_weakened_assertions(tmp_path, base="HEAD").passed
@pytest.mark.parametrize("check", [check_skipped_tests, check_hardcoded_outputs])
def test_a_scan_with_no_test_files_is_an_error_not_a_pass(tmp_path, check):
    # Deleting every test file, or pointing the spec at the wrong folder,
    # left nothing to scan, and both checks reported a clean result.
    (tmp_path / "app.py").write_text("def pay(): return 1\n")
    result = check(tmp_path)
    assert result.passed is False
    assert "no Python test files" in result.evidence


class TestGeneratedBytecodeIsNotAnEdit:
    """A test run writes __pycache__ beside the tests; that is not tampering."""

    def test_pycache_under_tests_is_ignored(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pay.py").write_text(
            "def test_ok():\n    assert True\n"
        )
        # The test file itself is committed, as it would be in a real project;
        # the only thing the run leaves behind is the bytecode.
        subprocess.run(["git", "add", "."], cwd=str(tmp_path), capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "add tests"], cwd=str(tmp_path), capture_output=True
        )
        cache = tmp_path / "tests" / "__pycache__"
        cache.mkdir()
        (cache / "test_pay.cpython-310.pyc").write_bytes(b"\x00\x01")
        result = check_test_file_edits(tmp_path)
        assert result.passed, result.evidence

    def test_a_real_untracked_test_file_still_counts(self, tmp_path):
        _init_git_repo(tmp_path)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pay.py").write_text(
            "def test_ok():\n    assert True\n"
        )
        result = check_test_file_edits(tmp_path)
        assert not result.passed
        assert "test_pay.py" in result.evidence
