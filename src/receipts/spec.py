"""Task spec parser — reads YAML task specifications."""

from pathlib import Path
from typing import Any

import yaml

# Every setting run_anti_gaming reads.
ANTI_GAMING_KEYS = frozenset({
    "forbid_test_edits",
    "forbid_skipped_tests",
    "forbid_hardcoded_outputs",
    "forbid_weakened_assertions",
    "base",
})


def parse_spec(spec_path: str) -> dict[str, Any]:
    """Parse a YAML task spec file.

    Args:
        spec_path: Path to the YAML file.

    Returns:
        Parsed spec dict with keys: goal, probes, anti_gaming.

    Raises:
        FileNotFoundError: If spec file doesn't exist.
        ValueError: If spec is malformed.
    """
    path = Path(spec_path)
    if not path.exists():
        raise FileNotFoundError(f"Task spec not found: {spec_path}")

    try:
        with open(path) as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        # A typo in the spec is the most common way to get here, and a raw
        # ParserError traceback says nothing about which line is wrong. This is
        # a malformed spec, which the caller already knows how to report.
        mark = getattr(exc, "problem_mark", None)
        where = " at line %d, column %d" % (mark.line + 1, mark.column + 1) if mark else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise ValueError("invalid YAML%s: %s" % (where, problem)) from exc

    if not isinstance(data, dict):
        raise ValueError("Task spec must be a YAML mapping")

    if "goal" not in data:
        raise ValueError("Task spec must have a 'goal' field")

    if "probes" not in data or not isinstance(data["probes"], list):
        raise ValueError("Task spec must have a 'probes' list")

    # With no probes there is nothing to verify, and the verdict would pass.
    if not data["probes"]:
        raise ValueError("Task spec must list at least one probe")

    # Normalize probe definitions: each list item is a single-key dict
    normalized_probes = []
    for probe_def in data["probes"]:
        if not isinstance(probe_def, dict) or len(probe_def) != 1:
            raise ValueError(
                f"Each probe must be a single-key mapping, got: {probe_def}"
            )
        probe_type = next(iter(probe_def))
        probe_config = probe_def[probe_type]
        if not isinstance(probe_config, dict):
            probe_config = {}
        normalized_probes.append({"type": probe_type, **probe_config})

    data["probes"] = normalized_probes

    # An anti_gaming key whose checks are all commented out parses as None,
    # and a misspelt check name would be ignored: either way the spec reads as
    # if it guards against gaming while nothing is checked.
    anti_gaming = data.get("anti_gaming")
    if anti_gaming is None:
        anti_gaming = {}
    if not isinstance(anti_gaming, dict):
        raise ValueError("'anti_gaming' must be a mapping of check names to settings")
    unknown = sorted(str(k) for k in anti_gaming if k not in ANTI_GAMING_KEYS)
    if unknown:
        raise ValueError(
            "unknown anti_gaming setting(s): %s (known: %s)"
            % (", ".join(unknown), ", ".join(sorted(ANTI_GAMING_KEYS)))
        )
    data["anti_gaming"] = anti_gaming

    return data
