"""The verify command is what a user actually runs; nothing tested it."""

import json

from click.testing import CliRunner

from receipts.cli import cli


SPEC = """
goal: "the readme exists"
probes:
  - file:
      path: "README.md"
      exists: true
"""


def write_spec(tmp_path, text=SPEC):
    spec = tmp_path / "task.yaml"
    spec.write_text(text)
    return spec


def test_a_satisfied_spec_verifies_with_exit_status_zero(tmp_path):
    (tmp_path / "README.md").write_text("a readme\n")
    spec = write_spec(tmp_path)
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path)])
    assert result.exit_code == 0, result.output


def test_a_failed_probe_makes_the_command_exit_non_zero(tmp_path):
    spec = write_spec(tmp_path, SPEC.replace("README.md", "MISSING.md"))
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path)])
    assert result.exit_code != 0, result.output


def test_json_output_is_parseable_and_says_whether_it_passed(tmp_path):
    (tmp_path / "README.md").write_text("a readme\n")
    spec = write_spec(tmp_path)
    result = CliRunner().invoke(cli, ["verify", str(spec), "--json", "--workdir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    verdict = json.loads(result.output)
    assert isinstance(verdict, dict)
    assert "passed" in verdict


def test_an_invalid_spec_is_reported_as_a_spec_error_not_a_traceback(tmp_path):
    spec = write_spec(tmp_path, "goal: [unclosed\n")
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path)])
    assert result.exit_code == 2, result.output
    assert "Error" in result.output
    assert "Traceback" not in result.output


def test_a_misspelt_anti_gaming_check_is_a_spec_error(tmp_path):
    (tmp_path / "README.md").write_text("a readme\n")
    spec = write_spec(tmp_path, SPEC + "anti_gaming:\n  forbid_test_edit: true\n")
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path)])
    assert result.exit_code == 2, result.output
    assert "forbid_test_edit" in result.output
def test_a_probe_that_raises_is_reported_as_a_failed_probe(tmp_path):
    # An invalid regex raised re.error out of verify(), so the command
    # printed a traceback and never reported the other probes.
    (tmp_path / "README.md").write_text("a readme\n")
    spec = write_spec(tmp_path, SPEC + (
        "  - file:\n"
        "      path: README.md\n"
        "      matches_regex: \"(unclosed\"\n"
    ))
    result = CliRunner().invoke(cli, ["verify", str(spec), "--json", "--workdir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    verdict = json.loads(result.output)
    first, second = verdict["probe_results"]
    assert first["passed"] is True
    assert second["passed"] is False
    assert "could not run" in second["evidence"]
def test_a_workdir_that_does_not_exist_is_an_error_not_a_pass(tmp_path):
    # With a typo in --workdir the skip check found no test files and passed,
    # and a probe asserting a file is absent passed too.
    spec = write_spec(tmp_path, (
        "goal: g\nprobes:\n  - file:\n      path: debug.log\n      exists: false\n"
        "anti_gaming:\n  forbid_skipped_tests: true\n"
    ))
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path / "typo")])
    assert result.exit_code == 2, result.output
    assert "Working directory not found" in result.output


def test_the_report_prints_probe_output_that_looks_like_markup(tmp_path):
    # Evidence quotes a probe's stderr. Printed as rich markup, "[/]" raised
    # MarkupError and "[red]" vanished from the report.
    spec = write_spec(tmp_path, (
        'goal: "g"\n'
        "probes:\n"
        "  - shell:\n"
        "      cmd: \"echo 'closing [/] tag [red]text' >&2; exit 3\"\n"
    ))
    result = CliRunner().invoke(cli, ["verify", str(spec), "--workdir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "closing [/] tag [red]text" in result.output
