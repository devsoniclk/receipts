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
