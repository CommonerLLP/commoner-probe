# SPDX-License-Identifier: MIT
"""str.isdigit() accepts characters that int() rejects, such as '¹'.

Each case here guards an int() call. Published pages do carry these characters,
so an unreadable value must take the caller's own "not a number" path.
"""

from __future__ import annotations

import pytest

from commoner_probe import gridview
from commoner_probe.admin_units import _code, _state_key
from commoner_probe.audit_pdf_index import get_state
from commoner_probe.parliament_qa_api import SansadProbe
from commoner_probe.sec_edgar_submissions import fetch_submissions


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payload):
        self._payload = payload

    def get(self, *args, **kwargs):
        return _Response(self._payload)


def test_admin_unit_codes_keep_an_unreadable_value_as_text():
    assert _code("¹8") == "¹8"
    assert _code("0553") == "553"
    _state_key("¹8")  # must not raise


def test_cag_state_lookup_reports_an_unknown_state():
    with pytest.raises(KeyError, match="unknown state"):
        get_state("¹8")


def test_gridview_does_not_call_an_unreadable_column_numeric():
    assert gridview.numeric_columns([{"n": "18"}, {"n": "¹8"}]) == []


def test_gridview_totals_skip_an_unreadable_cell():
    series = {2024: [{"n": "18"}, {"n": "¹8"}], 2025: [{"n": "20"}]}
    assert gridview.responsive_columns(series, ["n"]) == {"n": True}


def test_sec_cik_error_names_the_bad_value(tmp_path):
    with pytest.raises(ValueError, match="CIK must be 1 to 10 digits"):
        fetch_submissions(_Session({}), "¹8", tmp_path, contact="a@example.org")


def test_lok_sabha_terms_skip_an_unreadable_number():
    probe = SansadProbe.__new__(SansadProbe)
    probe.session = _Session([{"loksabha": "18"}, {"loksabha": "¹8"}])
    assert probe.ls_portal_terms() == [18]


def test_an_unreadable_declared_total_is_not_a_total():
    probe = SansadProbe.__new__(SansadProbe)
    probe.session = _Session([{"totalRecordSize": "¹8", "listOfQuestions": [{"quesNo": 1}]}])
    rows, declared = probe._ls_question_list_block(18, 1, 1)
    assert (len(rows), declared) == (1, None)
