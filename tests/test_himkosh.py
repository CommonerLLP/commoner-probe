# SPDX-License-Identifier: MIT
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from commoner_probe import himkosh
from commoner_probe.http_client import make_session
from commoner_probe.supervisor import PolitePacer, Task
from commoner_probe.treasury import TreasuryAdapter

_WFRM_HTML = """
<html><body>
<select name="ddlFinYear" id="ddlFinYear">
  <option value="2026">2026</option>
  <option value="2025">2025</option>
</select>
<select name="ddlHOD" id="ddlHOD">
  <option value="All HOD">All HOD</option>
  <option value="239">239-DIRECTOR WOMEN AND CHILD DEVELOPMENT</option>
</select>
</body></html>
"""

_SCHEMES = [
    {
        "BudId": "11977",
        "HOA": "19-2235-02-102-05-C90N-99-P-V-HONORARIUM",
        "BudgetType": "Revenue",
        "Allocation": "918825400.00",
        "Expenditure": "530705925.00",
        "Balance": "388119475.00",
        "Percentage": "57.76",
        "HOADesc": "19-SJE<br/>2235-SOCIAL WELFARE",
    },
    {
        "BudId": "12075",
        "HOA": "19-2235-02-001-01-S00N-01-N-V-SALARIES",
        "BudgetType": "Revenue",
        "Allocation": "19476000.00",
        "Expenditure": "19707990.00",
        "Balance": "-231990.00",
        "Percentage": "101.19",
        "HOADesc": "19-SJE<br/>SALARIES",
    },
]

_DDOS = [
    {
        "DDO": "CTO00-401 ( DISTT PROGRAMME OFFICER(HQ) WCD SHIMLA )",
        "Allocation": "918824445.00",
        "Expenditure": "530705925.00",
        "Balance": "388118520.00",
        "Percentage": "57.76",
    }
]


class _FakeHimkoshSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **_kwargs: Any) -> Any:
        assert "wfrmHODAllocation.aspx" in url
        return SimpleNamespace(text=_WFRM_HTML, raise_for_status=lambda: None)

    def post(self, url: str, **kwargs: Any) -> Any:
        payload = kwargs.get("json") or {}
        self.calls.append((url, payload))
        if url.endswith("/GetHODSchemeWise"):
            return SimpleNamespace(json=lambda: {"d": list(_SCHEMES)})
        if url.endswith("/GetHODSchemeWiseDDO"):
            return SimpleNamespace(json=lambda: {"d": list(_DDOS)})
        raise AssertionError(f"Unexpected ASMX URL: {url}")


def test_parse_hoa_segments_and_ddo_expansion():
    segs = himkosh.parse_hoa_segments("19-2235-02-102-05-C90N-99-P-V-HONORARIUM")
    assert segs["major_head"] == "2235"
    assert segs["minor_head"] == "102"
    assert segs["funding_share"] == "C90N"
    assert segs["object_head"] == "99"
    assert segs["object_name"] == "HONORARIUM"

    recs = himkosh.parse_scheme_records(
        [_SCHEMES[0]],
        fin_year="2025",
        hod="239",
        department="239-DIRECTOR WOMEN AND CHILD DEVELOPMENT",
        ddos_by_bud_id={"11977": _DDOS},
    )
    assert len(recs) == 1
    r = recs[0]
    assert r.ddo_code == "CTO00-401"
    assert r.expenditure_inr == 530705925.0
    assert r.extras["funding_share"] == "C90N"


def test_himkosh_adapter_seed_filter_and_harvest(tmp_path: Path):
    adapter = himkosh.HimkoshAdapter(hoa_contains="HONORARIUM", include_ddos=True)
    assert isinstance(adapter, TreasuryAdapter)

    sess = _FakeHimkoshSession()
    tasks = adapter.seed_tasks(sess, fin_years=["2025"])
    assert len(tasks) == 1
    assert tasks[0].key == "2025|239|Revenue"

    recs = adapter.fetch_task(sess, Task(key="2025|239|Revenue", payload=tasks[0].payload), pacer=PolitePacer(0.0))
    assert len(recs) == 1
    assert recs[0].object_head == "99"
    assert sess.calls[0][1]["finYear"] == "2025"
    assert sess.calls[0][1]["HOD"] == "239"
    assert sess.calls[1][1]["budId"] == "11977"

    res = himkosh.harvest_himkosh(
        tmp_path,
        fin_years=["2025"],
        hoa_contains="HONORARIUM",
        workers=1,
        rate_limit_sec=0.0,
        session_factory=_FakeHimkoshSession,
    )
    assert res["circuit_breaker_tripped"] is False
    assert (tmp_path / "MANIFEST.txt").exists()


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1",
    reason="Set COMMONER_LIVE_TESTS=1 to run live network tests.",
)
def test_himkosh_live_wcd_honorarium():
    sess = make_session(rate_limit_sec=0.0, verify=False)
    fys = himkosh.list_fin_years(sess)
    assert "2025" in fys
    schemes = himkosh.fetch_hod_schemes(sess, fin_year="2025", hod="239", plan="Revenue", unit="0")
    hon = [s for s in schemes if "-99-" in str(s.get("HOA") or "")]
    assert len(hon) >= 1
