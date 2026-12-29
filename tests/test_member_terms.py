# SPDX-License-Identifier: MIT
"""Rajya Sabha member terms, with the live answers of 2026-12-29."""

from __future__ import annotations

import pytest

from commoner_probe.members import MPRoster

RETIRED = {"termCount": 1, "memberName": "Gokhale, Shri Saket", "records": [
    {"termNumber": 1, "termPeriod": "18/07/2023-02/04/2026", "state": "West Bengal",
     "party": "All India Trinamool Congress", "reasonAndVacation": "Retirement", "vacationDate": None}]}
THREE = {"termCount": 3, "memberName": "Sibal, Shri Kapil", "records": [
    {"termNumber": 1, "termPeriod": "08/07/1998-07/07/2004", "state": "Bihar   ",
     "party": "Indian National Congress", "reasonAndVacation": "Elected to Lok Sabha", "vacationDate": "13/05/2004"},
    {"termNumber": 2, "termPeriod": "05/07/2016-04/07/2022", "state": "Uttar Pradesh",
     "party": "Indian National Congress", "reasonAndVacation": "Retirement", "vacationDate": None},
    {"termNumber": 3, "termPeriod": "05/07/2022-04/07/2028", "state": "Uttar Pradesh",
     "party": "Independent & Others", "reasonAndVacation": None, "vacationDate": None}]}


def roster(answer):
    class Session:
        def get(self, url, **kwargs):
            self.url = url
            return type("R", (), {"json": lambda s: answer, "raise_for_status": lambda s: None})()
    return MPRoster(session=Session())


def test_terms_have_iso_dates_and_say_why_they_ended():
    first, second, third = roster(THREE).rs_term_years(74)
    assert (first.start, first.end, first.ended, first.reason, first.state) == (
        "1998-07-08", "2004-07-07", "2004-05-13", "Elected to Lok Sabha", "Bihar")
    assert (second.reason, second.ended) == ("Retirement", None)
    assert (third.end, third.reason) == ("2028-07-04", None)
    assert first.source_url.endswith("mpCode=74") and first.fetched_at
    (only,) = roster(RETIRED).rs_term_years(2574)
    assert (only.member_name, only.end) == ("Gokhale, Shri Saket", "2026-04-02")


def test_a_short_answer_is_an_error():
    with pytest.raises(ValueError, match="3 term"):
        roster({**THREE, "records": THREE["records"][:1]}).rs_term_years(74)
    with pytest.raises(ValueError, match="244 member"):
        roster({"_metadata": {"totalElements": 244}, "records": []}).rs_sitting_members()


def test_sitting_members_lose_their_padding():
    (row,) = roster({"_metadata": {"totalElements": 1},
                     "records": [{"mpsno": 1929, "state": "Keralam      "}]}).rs_sitting_members()
    assert (row["mpsno"], row["state"]) == (1929, "Keralam") and "size=1000" in row["source_url"]
