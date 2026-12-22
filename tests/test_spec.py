"""Tests for spec parser."""

import tempfile
from pathlib import Path

import pytest
import yaml

from receipts.spec import parse_spec


def test_parse_valid_spec(tmp_path):
    spec = {
        "goal": "Test goal",
        "probes": [
            {"shell": {"cmd": "echo hello", "exit_code": 0}},
            {"file": {"path": "README.md", "exists": True}},
        ],
    }
    spec_file = tmp_path / "task.yaml"
    spec_file.write_text(yaml.dump(spec))

    result = parse_spec(str(spec_file))

    assert result["goal"] == "Test goal"
    assert len(result["probes"]) == 2
    assert result["probes"][0]["type"] == "shell"
    assert result["probes"][0]["cmd"] == "echo hello"
    assert result["probes"][1]["type"] == "file"
    assert result["probes"][1]["path"] == "README.md"
    assert result["anti_gaming"] == {}


def test_parse_missing_file():
    with pytest.raises(FileNotFoundError):
        parse_spec("/nonexistent/task.yaml")


def test_parse_missing_goal(tmp_path):
    spec_file = tmp_path / "task.yaml"
    spec_file.write_text(yaml.dump({"probes": []}))

    with pytest.raises(ValueError, match="goal"):
        parse_spec(str(spec_file))


def test_parse_missing_probes(tmp_path):
    spec_file = tmp_path / "task.yaml"
    spec_file.write_text(yaml.dump({"goal": "test"}))

    with pytest.raises(ValueError, match="probes"):
        parse_spec(str(spec_file))


def test_parse_anti_gaming_config(tmp_path):
    spec = {
        "goal": "Test",
        "probes": [{"shell": {"cmd": "echo ok"}}],
        "anti_gaming": {"forbid_test_edits": True},
    }
    spec_file = tmp_path / "task.yaml"
    spec_file.write_text(yaml.dump(spec))

    result = parse_spec(str(spec_file))
    assert result["anti_gaming"]["forbid_test_edits"] is True


def test_parse_empty_probes_rejected(tmp_path):
    spec_file = tmp_path / "task.yaml"
    spec_file.write_text("goal: Test\nprobes: []\n")
    with pytest.raises(ValueError, match="at least one probe"):
        parse_spec(str(spec_file))


def test_a_yaml_typo_is_a_value_error_that_names_the_line(tmp_path):
    # The CLI reports ValueError as "Invalid spec"; a raw yaml ParserError used
    # to escape and print a traceback instead.
    spec = tmp_path / "task.yaml"
    spec.write_text("goal: [unclosed\n")
    with pytest.raises(ValueError) as caught:
        parse_spec(str(spec))
    assert "invalid YAML" in str(caught.value)
    assert "line" in str(caught.value)


SPEC_HEAD = "goal: g\nprobes:\n  - file:\n      path: README.md\n"


def test_an_anti_gaming_section_with_every_check_commented_out_parses(tmp_path):
    # YAML reads a key with nothing under it as None; that used to reach
    # run_anti_gaming and crash with AttributeError.
    spec = tmp_path / "task.yaml"
    spec.write_text(SPEC_HEAD + "anti_gaming:\n  # forbid_test_edits: true\n")
    assert parse_spec(str(spec))["anti_gaming"] == {}


def test_a_misspelt_anti_gaming_check_is_rejected(tmp_path):
    # A typo used to drop the check silently, and the verdict passed with
    # "No anti-gaming checks configured".
    spec = tmp_path / "task.yaml"
    spec.write_text(SPEC_HEAD + "anti_gaming:\n  forbid_skiped_tests: true\n")
    with pytest.raises(ValueError, match="forbid_skiped_tests"):
        parse_spec(str(spec))


def test_an_anti_gaming_section_that_is_not_a_mapping_is_rejected(tmp_path):
    spec = tmp_path / "task.yaml"
    spec.write_text(SPEC_HEAD + "anti_gaming:\n  - forbid_test_edits\n")
    with pytest.raises(ValueError, match="anti_gaming"):
        parse_spec(str(spec))

@pytest.mark.parametrize("written", ["1234567", "0123456"])
def test_a_commit_hash_yaml_reads_as_a_number_is_rejected(tmp_path, written):
    # An all digit short hash is an int to YAML, and a leading zero makes it
    # octal, so the check looked up the wrong ref and called it missing.
    spec = tmp_path / "task.yaml"
    spec.write_text(SPEC_HEAD + "anti_gaming:\n  forbid_test_edits: true\n"
                    "  base: %s\n" % written)
    with pytest.raises(ValueError, match="quote it"):
        parse_spec(str(spec))


def test_a_quoted_commit_hash_is_accepted(tmp_path):
    spec = tmp_path / "task.yaml"
    spec.write_text(SPEC_HEAD + "anti_gaming:\n  base: '0123456'\n")
    assert parse_spec(str(spec))["anti_gaming"]["base"] == "0123456"


@pytest.mark.parametrize("probe", [
    "  - http:\n      url: http://localhost:8000/health\n      expect_stauts: 404\n",
    "  - file:\n      path: README.md\n      contain: done\n",
    "  - tests:\n      cmd: pytest\n      must-pass: true\n",
], ids=["http", "file", "tests"])
def test_a_misspelt_probe_setting_is_rejected(tmp_path, probe):
    # A typo used to be ignored, so the probe ran without the check its
    # author wrote and could pass on any response or any file.
    spec = tmp_path / "task.yaml"
    spec.write_text("goal: g\nprobes:\n" + probe)
    with pytest.raises(ValueError, match="unknown setting"):
        parse_spec(str(spec))


def test_every_documented_probe_setting_is_accepted(tmp_path):
    spec = tmp_path / "task.yaml"
    spec.write_text(
        "goal: g\nprobes:\n"
        "  - shell: {cmd: make, exit_code: 0, timeout: 5, working_dir: .}\n"
        "  - http: {url: 'http://x', method: GET, expect_status: 200,"
        " expect_json: {a: 1}, json_path: a, json_path_value: 1, timeout: 5}\n"
        "  - file: {path: a, exists: true, contains: b, matches_regex: c, is_dir: false}\n"
        "  - tests: {cmd: pytest, must_pass: true, timeout: 5, working_dir: .,"
        " require_test_count: false}\n"
    )
    assert len(parse_spec(str(spec))["probes"]) == 4
