from __future__ import annotations

from serve.forms import _int_or_raw, build_spec_from_form


def test_int_or_raw_converts_ascii_digits():
    assert _int_or_raw("123") == 123


def test_int_or_raw_rejects_non_ascii_digits():
    assert _int_or_raw("١٢٣") == "١٢٣"
    assert _int_or_raw("１２３") == "１２３"
    assert _int_or_raw("²") == "²"


def test_form_virtuals_keep_non_ascii_digits_as_text():
    spec = build_spec_from_form({"min_stars": "١٢٣"})

    assert spec["virtual"]["min_stars"] == "١٢٣"


def test_form_last_commit_to_becomes_a_virtual():
    spec = build_spec_from_form({"last_commit_to": "2026-11-15"})

    assert spec["virtual"]["last_commit_to"] == "2026-11-15"
    assert "pushed:" not in spec["q"]
