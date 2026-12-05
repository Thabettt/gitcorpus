"""The offline integrated-CSV builders keep unknown history blank (roadmap R11).

Writing a missing coverage as 0 made every Go repo, ~2,000 JS/TS repos and 199
Rust repos look like "nothing of the history was read" instead of "unknown".
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def from_db():
    return _load("build_integrated_csv")


@pytest.fixture(scope="module")
def from_csvs():
    return _load("build_integrated_from_csvs")


def test_db_builder_keeps_unknown_coverage_blank(from_db):
    assert from_db.history_cells({}) == ("", "")
    assert from_db.history_cells({"history_coverage": None, "history_complete": None}) == ("", "")
    assert from_db.history_cells({"history_coverage": 0.0, "history_complete": False}) == (
        0.0,
        "false",
    )
    assert from_db.history_cells({"history_coverage": 1.0, "history_complete": True}) == (
        1.0,
        "true",
    )


def test_csv_builder_keeps_unknown_coverage_blank(from_csvs):
    assert from_csvs.history_cells({}) == ("", "")
    assert from_csvs.history_cells({"history_coverage": "", "history_complete": ""}) == ("", "")
    assert from_csvs.history_cells({"history_coverage": "0.25", "history_complete": "false"}) == (
        0.25,
        "false",
    )
    assert from_csvs.history_cells({"history_coverage": "1.0", "history_complete": "true"}) == (
        1.0,
        "true",
    )


def test_compare_export_keeps_unknown_completeness_blank():
    # Known defect X-1: an unknown history_complete was written as "false".
    from datetime import UTC, datetime

    from serve import runs

    header = runs.INTEGRATED_CSV_HEADER
    row = [None] * 25
    row[1] = "octo/one"
    row[11] = {"agents": [], "history_coverage": None, "history_complete": None}
    cells = runs._integrated_row_cells(tuple(row), "Rust", datetime(2026, 12, 5, tzinfo=UTC))
    assert cells[header.index("history_complete")] == ""
    assert cells[header.index("history_coverage")] == ""


def test_csv_builder_keeps_a_missing_commit_ratio_blank(from_csvs):
    assert from_csvs.optional_float("") == ""
    assert from_csvs.optional_float(None) == ""
    assert from_csvs.optional_float("0.25") == 0.25
    assert from_csvs.optional_float("0") == 0.0


# --- Two-bound headline and the separate lines, per repo ---------------------------

_USED = {
    "agents": ["Claude"],
    "use_evidence_families": ["Claude"],
    "review_only_families": [],
    "other_current_families": [],
}
_CONFIGURED = {**_USED, "use_evidence_families": []}
_REVIEW_ONLY = {
    "agents": [],
    "use_evidence_families": [],
    "review_only_families": ["CodeRabbit"],
    "other_current_families": ["Serena", "SpecKit"],
}
_OLD = {"agents": ["Claude"]}  # a document written before these fields existed


@pytest.mark.parametrize(
    "document, expected",
    [
        (_USED, ("true", "false", "")),
        (_CONFIGURED, ("false", "false", "")),
        (_REVIEW_ONLY, ("false", "true", "Serena|SpecKit")),
        (_OLD, ("", "", "")),
    ],
)
def test_db_builder_writes_the_lower_bound_and_separate_lines(from_db, document, expected):
    assert from_db.headline_cells(document) == expected


@pytest.mark.parametrize(
    "document, expected",
    [
        (_USED, ("true", "false", "")),
        (_REVIEW_ONLY, ("false", "true", "Serena|SpecKit")),
        (_OLD, ("", "", "")),
    ],
)
def test_compare_export_writes_the_lower_bound_and_separate_lines(document, expected):
    from datetime import UTC, datetime

    from serve import runs

    header = runs.INTEGRATED_CSV_HEADER
    row = [None] * 25
    row[1] = "octo/one"
    row[11] = document
    cells = runs._integrated_row_cells(tuple(row), "Rust", datetime(2026, 12, 5, tzinfo=UTC))
    assert len(cells) == len(header)
    got = tuple(cells[header.index(name)] for name in _NEW_COLUMNS)
    assert got == expected


_NEW_COLUMNS = ("use_evidence_present", "review_only", "other_agents")


def test_every_integrated_builder_carries_the_new_columns(from_db, from_csvs):
    from serve import runs

    for header in (runs.INTEGRATED_CSV_HEADER, from_db.COLUMNS, from_csvs.COLUMNS):
        assert all(name in header for name in _NEW_COLUMNS)
