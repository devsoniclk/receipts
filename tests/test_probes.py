"""Tests for probes."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from receipts.probes.base import ProbeResult
from receipts.probes.shell import ShellProbe
from receipts.probes.file import FileProbe
from receipts.probes.tests import TestProbe, names_a_test_runner


class TestProbeResult:
    def test_str_pass(self):
        r = ProbeResult(passed=True, evidence="all good")
        assert "[PASS]" in str(r)

    def test_str_fail(self):
        r = ProbeResult(passed=False, evidence="broken")
        assert "[FAIL]" in str(r)


class TestShellProbe:
    def test_success(self, tmp_path):
        probe = ShellProbe({"cmd": "echo hello", "exit_code": 0})
        result = probe.run(tmp_path)
        assert result.passed
        assert "hello" in result.details["stdout"]

    def test_wrong_exit_code(self, tmp_path):
        probe = ShellProbe({"cmd": "exit 1", "exit_code": 0})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "1" in result.evidence

    def test_no_command(self, tmp_path):
        probe = ShellProbe({})
        result = probe.run(tmp_path)
        assert not result.passed

    def test_timeout(self, tmp_path):
        probe = ShellProbe({"cmd": "sleep 10", "timeout": 1})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "timed out" in result.evidence


class TestProbesReadOutputThatIsNotUtf8:
    """A Latin-1 byte in a command's output is not the command failing."""

    def test_shell_probe(self, tmp_path):
        result = ShellProbe({"cmd": "printf 'caf\\351\\n'"}).run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["stdout"].startswith("caf")

    def test_tests_probe(self, tmp_path):
        probe = TestProbe({"cmd": "printf 'fixture caf\\351\\n1 passed in 0.01s\\n'",
                           "require_known_runner": False})
        result = probe.run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["total"] == 1


class TestFileProbe:
    def test_file_exists(self, tmp_path):
        (tmp_path / "test.txt").write_text("hello")
        probe = FileProbe({"path": "test.txt", "exists": True})
        result = probe.run(tmp_path)
        assert result.passed

    def test_file_not_exists(self, tmp_path):
        probe = FileProbe({"path": "missing.txt", "exists": True})
        result = probe.run(tmp_path)
        assert not result.passed

    def test_file_should_not_exist(self, tmp_path):
        probe = FileProbe({"path": "missing.txt", "exists": False})
        result = probe.run(tmp_path)
        assert result.passed

    def test_contains(self, tmp_path):
        (tmp_path / "f.txt").write_text("hello world")
        probe = FileProbe({"path": "f.txt", "contains": "world"})
        result = probe.run(tmp_path)
        assert result.passed

    def test_contains_fail(self, tmp_path):
        (tmp_path / "f.txt").write_text("hello world")
        probe = FileProbe({"path": "f.txt", "contains": "xyz"})
        result = probe.run(tmp_path)
        assert not result.passed

    def test_matches_regex(self, tmp_path):
        (tmp_path / "f.txt").write_text("version: 1.2.3")
        probe = FileProbe({"path": "f.txt", "matches_regex": r"version: \d+\.\d+\.\d+"})
        result = probe.run(tmp_path)
        assert result.passed

    @pytest.mark.parametrize("key, value, text", [
        ("contains", 2, "version 2\n"),
        ("contains", 1.5, "ratio: 1.5\n"),
        ("matches_regex", 404, "status 404\n"),
    ])
    def test_a_number_from_yaml_is_matched_as_text(self, tmp_path, key, value, text):
        # `contains: 2` is an int once YAML has read it, and `2 in content`
        # raised TypeError out of the whole verification.
        (tmp_path / "f.txt").write_text(text)
        assert FileProbe({"path": "f.txt", key: value}).run(tmp_path).passed
        (tmp_path / "f.txt").write_text("nothing here\n")
        assert not FileProbe({"path": "f.txt", key: value}).run(tmp_path).passed

    def test_is_dir(self, tmp_path):
        (tmp_path / "mydir").mkdir()
        probe = FileProbe({"path": "mydir", "is_dir": True})
        result = probe.run(tmp_path)
        assert result.passed

    @pytest.mark.parametrize("key", ["contains", "matches_regex"])
    def test_a_content_check_with_is_dir_fails_instead_of_being_ignored(self, tmp_path, key):
        # The directory branch returned a pass before the content checks ran,
        # so the probe passed whatever the expected content was.
        (tmp_path / "mydir").mkdir()
        result = FileProbe({"path": "mydir", "is_dir": True, key: "done"}).run(tmp_path)
        assert not result.passed
        assert "is_dir" in result.evidence

    def test_no_path(self, tmp_path):
        probe = FileProbe({})
        result = probe.run(tmp_path)
        assert not result.passed


class TestTestProbe:
    def test_parse_pytest_output(self):
        probe = TestProbe({"cmd": "echo"})
        info = probe._parse_output("10 passed, 2 failed, 1 skipped in 3.5s")
        assert info["passed"] == 10
        assert info["failures"] == 2
        assert info["skipped"] == 1

    def test_parse_unittest_output(self):
        probe = TestProbe({"cmd": "echo"})
        info = probe._parse_output("Ran 5 tests in 0.1s\n\nOK")
        assert info["passed"] == 5

    def test_no_command(self, tmp_path):
        probe = TestProbe({})
        result = probe.run(tmp_path)
        assert not result.passed


def test_file_content_check_on_directory_fails(tmp_path):
    from receipts.probes.file import FileProbe

    (tmp_path / "out").mkdir()
    result = FileProbe({"path": "out", "contains": "done"}).run(tmp_path)
    assert result.passed is False
    assert "not a file" in result.evidence


class TestTestProbeRunsSomething:
    """A suite that ran nothing must not be reported as a passing suite."""

    def test_zero_tests_fails(self, tmp_path):
        (tmp_path / "tests").mkdir()
        probe = TestProbe({"cmd": "python3 -m unittest discover -s tests"})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "ran no tests" in result.evidence
        assert result.details["total"] == 0

    def test_command_with_no_test_output_fails(self, tmp_path):
        probe = TestProbe({"cmd": "true"})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "could not read a test count" in result.evidence

    def test_count_requirement_can_be_waived(self, tmp_path):
        probe = TestProbe({"cmd": "true", "require_test_count": False})
        result = probe.run(tmp_path)
        assert result.passed

    def test_unittest_total(self):
        info = TestProbe({"cmd": "x"})._parse_output("Ran 7 tests in 0.2s\n\nOK")
        assert info["total"] == 7
        assert info["passed"] == 7
        assert info["count_read"] is True

    def test_tap_output(self):
        info = TestProbe({"cmd": "x"})._parse_output("# tests 4\n# pass 4\n# fail 0\n")
        assert info["total"] == 4
        assert info["passed"] == 4

    def test_pytest_total_sums_outcomes(self):
        info = TestProbe({"cmd": "x"})._parse_output("10 passed, 2 failed, 1 skipped in 3.5s")
        assert info["total"] == 13
        assert info["count_read"] is True

    def test_real_passing_suite_still_passes(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_ok.py").write_text(
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_one(self):\n"
            "        self.assertEqual(1, 1)\n"
        )
        probe = TestProbe({"cmd": "python3 -m unittest discover -s tests"})
        result = probe.run(tmp_path)
        assert result.passed
        assert result.details["total"] == 1


class TestTestProbeEverythingSkipped:
    """Skipping every test exits 0 and checks nothing, like running none."""

    def _suite(self, tmp_path, decorator):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pay.py").write_text(
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            f"    {decorator}\n"
            "    def test_pay(self):\n"
            "        self.assertEqual(1, 2)\n"
            "    def test_refund(self):\n"
            "        self.assertEqual(1, 1)\n"
        )

    def test_a_unittest_run_that_skipped_everything_fails(self, tmp_path):
        # "Ran 1 test ... OK (skipped=1)" used to read as one passing test.
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pay.py").write_text(
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    @unittest.skip('later')\n"
            "    def test_pay(self):\n"
            "        self.assertEqual(1, 2)\n"
        )
        result = TestProbe({"cmd": f"{sys.executable} -m unittest discover -s tests"}).run(tmp_path)
        assert not result.passed
        assert "skipped" in result.evidence
        assert result.details["passed"] == 0

    def test_a_pytest_run_that_skipped_everything_says_so(self, tmp_path):
        (tmp_path / "test_pay.py").write_text(
            "import pytest\n\n@pytest.mark.skip\ndef test_pay():\n    assert 1 == 2\n"
        )
        result = TestProbe({"cmd": f"{sys.executable} -m pytest -q -p no:cacheprovider"}).run(tmp_path)
        assert not result.passed
        assert "every test the command found was skipped" in result.evidence

    def test_a_jest_run_that_skipped_everything_fails(self, tmp_path):
        # jest exits 0 here, and the "3 total" alone read as three tests run.
        probe = TestProbe({"cmd": "echo 'Tests:       2 skipped, 1 todo, 3 total'"})
        result = probe.run(tmp_path)
        assert not result.passed
        assert result.details["skipped"] == 3

    def test_a_run_with_some_skips_still_passes(self, tmp_path):
        self._suite(tmp_path, "@unittest.skip('later')")
        result = TestProbe({"cmd": f"{sys.executable} -m unittest discover -s tests"}).run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["passed"] == 1
        assert result.details["skipped"] == 1
class TestGoTestOutput:
    # Real `go test ./...` output for a package whose only test function was
    # renamed testPay, so go found nothing to run and still exited 0.
    NO_TESTS = "ok  \texample.com/pay\t0.011s [no tests to run]\n"

    def test_a_package_with_no_tests_to_run_is_not_a_passing_test(self, tmp_path):
        probe = TestProbe({"cmd": "printf '%s' '" + self.NO_TESTS + "'"})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "ran no tests" in result.evidence

    def test_cached_no_tests_lines_do_not_count_either(self):
        info = TestProbe({"cmd": "x"})._parse_output(
            "ok  \texample.com/pay\t(cached) [no tests to run]\n"
            "ok  \texample.com/ledger\t0.004s\n"
        )
        assert info["total"] == 1

    def test_packages_that_ran_tests_still_count(self, tmp_path):
        probe = TestProbe({"cmd": "printf 'ok  \\texample.com/pay\\t0.004s\\n'",
                           "require_known_runner": False})
        result = probe.run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["total"] == 1


class TestHttpProbeStatus:
    """An HTTP probe with no expected status must not pass on an error."""

    @pytest.fixture
    def server(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code = int(self.path.strip("/") or 200)
                body = b'{"status": "ok"}'
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
        httpd.shutdown()
        httpd.server_close()

    @pytest.mark.parametrize("code", [404, 500, 503])
    def test_an_error_status_fails_when_none_is_expected(self, server, code, tmp_path):
        from receipts.probes.http import HttpProbe

        result = HttpProbe({"url": f"{server}/{code}"}).run(tmp_path)
        assert not result.passed
        assert str(code) in result.evidence

    def test_an_error_status_fails_even_when_the_json_matches(self, server, tmp_path):
        from receipts.probes.http import HttpProbe

        probe = HttpProbe({"url": f"{server}/500", "expect_json": {"status": "ok"}})
        assert not probe.run(tmp_path).passed

    @pytest.mark.parametrize("code", [200, 204, 302])
    def test_a_success_or_redirect_passes_when_none_is_expected(self, server, code, tmp_path):
        from receipts.probes.http import HttpProbe

        assert HttpProbe({"url": f"{server}/{code}"}).run(tmp_path).passed

    def test_an_expected_error_status_still_passes(self, server, tmp_path):
        from receipts.probes.http import HttpProbe

        assert HttpProbe({"url": f"{server}/404", "expect_status": 404}).run(tmp_path).passed


class TestHttpProbeJsonTypes:
    """A JSON boolean is not the number 1 or 0."""

    def _run(self, tmp_path, body, **config):
        import httpx
        from receipts.probes.http import HttpProbe

        with patch("receipts.probes.http.httpx.request",
                   return_value=httpx.Response(200, json=body)):
            return HttpProbe({"url": "http://x/health", **config}).run(tmp_path)

    @pytest.mark.parametrize("body, expected", [
        ({"count": True}, {"count": 1}),
        ({"enabled": 1}, {"enabled": True}),
        ({"errors": False}, {"errors": 0}),
        ({"data": {"ok": 1}}, {"data": {"ok": True}}),
        ({"flags": [1, 0]}, {"flags": [True, False]}),
    ])
    def test_a_boolean_and_a_number_do_not_match(self, tmp_path, body, expected):
        assert not self._run(tmp_path, body, expect_json=expected).passed

    def test_json_path_value_keeps_them_apart_too(self, tmp_path):
        result = self._run(tmp_path, {"ok": 1}, json_path="ok", json_path_value=True)
        assert not result.passed

    @pytest.mark.parametrize("body, expected", [
        ({"count": 10}, {"count": 10.0}),
        ({"ok": True, "items": [1, "a"]}, {"ok": True, "items": [1, "a"]}),
        ({"data": {"ok": False}}, {"data": {"ok": False}}),
    ])
    def test_matching_values_still_pass(self, tmp_path, body, expected):
        assert self._run(tmp_path, body, expect_json=expected).passed


class TestHttpProbeMissingJson:
    """A key or path that is not in the body is not a JSON null."""

    def _run(self, tmp_path, body, **config):
        import httpx
        from receipts.probes.http import HttpProbe

        with patch("receipts.probes.http.httpx.request",
                   return_value=httpx.Response(200, json=body)):
            return HttpProbe({"url": "http://x/health", **config}).run(tmp_path)

    @pytest.mark.parametrize("path", ["user.id", "items.3", "user.id.value"])
    def test_a_json_path_that_is_not_there_fails(self, tmp_path, path):
        result = self._run(tmp_path, {"user": {}, "items": [1]}, json_path=path)
        assert not result.passed
        assert "not found" in result.evidence

    def test_an_expected_null_does_not_match_a_missing_key(self, tmp_path):
        result = self._run(tmp_path, {"status": "ok"}, expect_json={"error": None})
        assert not result.passed
        assert "json.error: missing" in result.evidence

    @pytest.mark.parametrize("config", [
        {"json_path": "user.id"},
        {"json_path": "user.deleted_at"},
        {"expect_json": {"user.deleted_at": None}},
        {"json_path": "items.0", "json_path_value": 1},
    ])
    def test_a_path_that_is_there_still_passes(self, tmp_path, config):
        body = {"user": {"id": 7, "deleted_at": None}, "items": [1]}
        assert self._run(tmp_path, body, **config).passed


class TestTestProbeReadsOnlyTheSummary:
    """Text printed during a run is not a test outcome."""

    def test_a_passing_unittest_run_that_logs_an_error_count_passes(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_api.py").write_text(
            "import sys, unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_missing(self):\n"
            "        sys.stderr.write('GET /missing 404 error\\n')\n"
            "        self.assertEqual(1, 1)\n"
        )
        result = TestProbe({"cmd": f"{sys.executable} -m unittest discover -s tests"}).run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["errors"] == 0

    def test_a_passing_pytest_run_that_prints_failed_passes(self, tmp_path):
        (tmp_path / "test_login.py").write_text(
            "def test_lockout():\n"
            "    print('3 failed logins, 2 errors logged')\n"
            "    assert True\n"
        )
        result = TestProbe(
            {"cmd": f"{sys.executable} -m pytest -s -q -p no:cacheprovider"}
        ).run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["failures"] == 0
        assert result.details["errors"] == 0
        assert result.details["total"] == 1

    def test_a_pytest_run_whose_test_prints_a_unittest_summary_passes(self, tmp_path):
        # "Ran 0 tests" printed by a test was read ahead of pytest's own
        # "2 passed" line, and the run failed as one that ran nothing.
        (tmp_path / "test_wrapper.py").write_text(
            "def test_empty_suite():\n"
            "    print('Ran 0 tests in 0.000s')\n"
            "    print('OK')\n\n"
            "def test_two():\n"
            "    assert True\n"
        )
        result = TestProbe(
            {"cmd": f"{sys.executable} -m pytest -s -q -p no:cacheprovider"}
        ).run(tmp_path)
        assert result.passed, result.evidence
        assert result.details["total"] == 2

    def test_a_unittest_run_whose_test_prints_a_pytest_summary_passes(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_wrapper.py").write_text(
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_report(self):\n"
            "        print('1 failed, 2 passed in 0.05s')\n"
        )
        result = TestProbe({"cmd": f"{sys.executable} -m unittest discover -s tests"}).run(tmp_path)
        assert result.passed, result.evidence
        assert (result.details["total"], result.details["failures"]) == (1, 0)

    def test_a_failing_pytest_run_is_still_counted(self, tmp_path):
        (tmp_path / "test_pay.py").write_text(
            "def test_ok():\n    assert True\n\ndef test_bad():\n    assert 1 == 2\n"
        )
        result = TestProbe(
            {"cmd": f"{sys.executable} -m pytest -q -p no:cacheprovider"}
        ).run(tmp_path)
        assert not result.passed
        assert result.details["failures"] == 1
        assert result.details["passed"] == 1

    @pytest.mark.parametrize("output, expected", [
        ("==== 2 failed, 3 passed, 1 error in 0.40s ====", (3, 2, 1)),
        ("3 passed, 2 errors in 1.2 seconds", (3, 0, 2)),
        ("Test Suites: 2 failed, 2 total\nTests:       1 failed, 9 passed, 10 total", (9, 1, 0)),
    ])
    def test_runner_summaries(self, output, expected):
        info = TestProbe({"cmd": "x"})._parse_output(output)
        assert (info["passed"], info["failures"], info["errors"]) == expected

    def test_a_failed_unittest_run_counts_its_failures(self):
        info = TestProbe({"cmd": "x"})._parse_output(
            "Ran 4 tests in 0.1s\n\nFAILED (failures=1, errors=1, skipped=1)\n"
        )
        assert (info["failures"], info["errors"], info["skipped"], info["passed"]) == (1, 1, 1, 1)

    def test_an_expected_failure_is_not_a_failure(self):
        info = TestProbe({"cmd": "x"})._parse_output(
            "Ran 2 tests in 0.1s\n\nOK (expected failures=1)\n"
        )
        assert info["failures"] == 0


class TestTheCommandHasToNameARunner:
    """A summary line is text; only the command says who wrote it."""

    def test_the_echo_cheat_fails(self, tmp_path):
        probe = TestProbe({"cmd": 'echo "===== 1 passed in 0.01s ====="'})
        result = probe.run(tmp_path)
        assert not result.passed
        assert "does not name a test runner" in result.evidence

    def test_a_direct_pytest_call_passes(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_ok.py").write_text(
            "def test_ok():\n    assert True\n"
        )
        probe = TestProbe({"cmd": f"{sys.executable} -m pytest -q tests"})
        result = probe.run(tmp_path)
        assert result.passed, result.evidence

    def test_make_test_fails_until_the_wrapper_is_allowed(self, tmp_path):
        (tmp_path / "Makefile").write_text(
            "test:\n\t@echo '===== 1 passed in 0.01s ====='\n"
        )
        assert not TestProbe({"cmd": "make test"}).run(tmp_path).passed
        waived = TestProbe({"cmd": "make test", "require_known_runner": False})
        assert waived.run(tmp_path).passed

    def test_npm_test_fails_until_the_wrapper_is_allowed(self, tmp_path):
        (tmp_path / "package.json").write_text(
            '{"name": "x", "version": "1.0.0", '
            '"scripts": {"test": "echo \\"===== 1 passed in 0.01s =====\\""}}'
        )
        assert not TestProbe({"cmd": "npm test --silent"}).run(tmp_path).passed
        waived = TestProbe({"cmd": "npm test --silent", "require_known_runner": False})
        assert waived.run(tmp_path).passed

    def test_runner_names(self):
        for cmd in ["pytest -q", "python3 -m pytest tests", "python -m unittest",
                    "unittest discover", "npx jest", "node --test", "go test ./...",
                    "tox", "/usr/bin/pytest tests/", "FOO=1 pytest"]:
            assert names_a_test_runner(cmd), cmd
        for cmd in ["make test", "npm test", "echo '1 passed'", "true",
                    "python3 -c \"print('1 passed')\"", "bash -c 'pytest'"]:
            assert not names_a_test_runner(cmd), cmd
