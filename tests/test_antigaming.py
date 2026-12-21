"""Tests for anti-gaming detection."""

import subprocess
from pathlib import Path

import pytest

from receipts.antigaming import (
    check_hardcoded_outputs,
    check_skipped_tests,
    check_test_file_edits,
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

    def test_edited_tests_dir(self, tmp_path):
        _init_git_repo(tmp_path)
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_foo.py").write_text("def test_ok(): pass")
        result = check_test_file_edits(tmp_path)
        assert not result.passed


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
