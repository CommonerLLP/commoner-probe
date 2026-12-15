# SPDX-License-Identifier: MIT
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from commoner_probe import odisha_treasury
from commoner_probe.http_client import make_session
from commoner_probe.supervisor import PolitePacer
from commoner_probe.treasury import TreasuryAdapter

_LOV_HTML = """
<table>
  <tr><td>ANGWCD001&nbsp;</td><td>ANGWCD001-Child Development Project Officer Anugola&nbsp;</td></tr>
  <tr><td>FIN001&nbsp;</td><td>FIN001-Finance Officer&nbsp;</td></tr>
</table>
"""

_REDIRECT_HTML = (
    '<html><body><script>window.location.href ="'
    'https://www.odishatreasury.gov.in/reports/generate?reportParams=TEST123";</script></body></html>'
)

_PDF_TEXT = """
                                 DDO Wise Expenditure & Allotment
DDO Code & Designation:                 ANGWCD001               Child Development Project Officer Anugola

36-2235-02-102-3259-08001-013-21-1-2
                   23-Mar-26         1878371           1          225306         182566           0                0     42740

36-2235-02-796-3864-20002-049-21-1-2
                   05-Mar-26         1757703           1           56760              0           0                0     56760
"""


class _FakeOdishaSession:
    def get(self, url: str, **_kwargs: Any) -> Any:
        if "Lov?" in url:
            return SimpleNamespace(content=b"ok", text="ok", raise_for_status=lambda: None)
        if "BodyFrame.jsp" in url:
            return SimpleNamespace(
                content=_LOV_HTML.encode("utf-8"),
                text=_LOV_HTML,
                raise_for_status=lambda: None,
            )
        if "DdoReportServerExp.do" in url:
            return SimpleNamespace(
                content=_REDIRECT_HTML.encode("utf-8"),
                text=_REDIRECT_HTML,
                raise_for_status=lambda: None,
            )
        if "/reports/generate" in url:
            return SimpleNamespace(
                content=b"%PDF-1.5\nfake",
                text="%PDF-1.5\nfake",
                raise_for_status=lambda: None,
            )
        raise AssertionError(f"Unexpected URL: {url}")


def test_parse_ddo_lov_and_pdf_text():
    ddos = odisha_treasury.parse_ddo_lov_html(
        _LOV_HTML, name_contains="Child Development Project Officer"
    )
    assert ddos == [
        {
            "ddo_code": "ANGWCD001",
            "ddo_name": "ANGWCD001-Child Development Project Officer Anugola",
        }
    ]

    with pytest.raises(ValueError):
        odisha_treasury.extract_pdf_text(b"<html>not a pdf</html>")

    recs = odisha_treasury.parse_ddo_exp_pdf_text(_PDF_TEXT, fin_year="2025")
    assert len(recs) == 2
    assert recs[0].ddo_code == "ANGWCD001"
    assert recs[0].major_head == "2235"
    assert recs[0].minor_head == "102"
    assert recs[0].object_head == "013"
    assert recs[0].allotment_inr == 225306.0
    assert recs[0].expenditure_inr == 182566.0
    assert recs[1].minor_head == "796"
    assert recs[1].balance_inr == 56760.0


def test_odisha_adapter_and_harvest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    adapter = odisha_treasury.OdishaTreasuryAdapter(
        pdf_text_extractor=lambda _b: _PDF_TEXT,
    )
    assert isinstance(adapter, TreasuryAdapter)

    sess = _FakeOdishaSession()
    tasks = adapter.seed_tasks(sess, fin_years=["2025"])
    assert len(tasks) == 1
    assert tasks[0].key == "2025|ANGWCD001"

    recs = adapter.fetch_task(sess, tasks[0], pacer=PolitePacer(0.0))
    assert len(recs) == 2

    monkeypatch.setattr(odisha_treasury, "extract_pdf_text", lambda _b: _PDF_TEXT)
    out = odisha_treasury.harvest_odisha_treasury(
        tmp_path,
        fin_years=["2025"],
        ddo_codes=["ANGWCD001"],
        workers=1,
        rate_limit_sec=0.0,
        session_factory=_FakeOdishaSession,
    )
    assert out["circuit_breaker_tripped"] is False
    assert (tmp_path / "MANIFEST.txt").exists()


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1",
    reason="Set COMMONER_LIVE_TESTS=1 to run live network tests.",
)
def test_odisha_live_cdpo_report():
    sess = make_session(rate_limit_sec=0.0, verify=False)
    adapter = odisha_treasury.OdishaTreasuryAdapter(ddo_codes=["ANGWCD001"])
    tasks = adapter.seed_tasks(sess, fin_years=["2025"])
    recs = adapter.fetch_task(sess, tasks[0])
    assert len(recs) >= 1
    assert recs[0].major_head == "2235"
