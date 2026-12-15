# SPDX-License-Identifier: MIT
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from commoner_probe import koshvani
from commoner_probe.http_client import make_session
from commoner_probe.supervisor import PolitePacer
from commoner_probe.treasury import TreasuryAdapter

_HOME_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS1" />
<input type="hidden" name="__EVENTVALIDATION" value="EV1" />
<select name="ddlFinYear">
  <option value="2026-2027">2026-2027</option>
  <option value="2025-2026">2025-2026</option>
</select>
</body></html>
"""

_GRANT_OBJ_HTML = """
<html><body><table>
  <tr><td>Fin Year: 2025-2026 Upto Month: March</td></tr>
  <tr>
    <td>049</td><td>महिला एवं बाल कल्याण विभाग</td><td>01</td><td>वेतन</td>
    <td>4700609000.00</td><td>3863424200.00</td><td>2329271593.00</td>
    <td>0.00</td><td>2329271593.00</td><td>49.55</td><td>60.29</td>
  </tr>
  <tr>
    <td></td><td></td><td>07</td><td>मानदेय</td>
    <td>9960400000.00</td><td>9827900000.00</td><td>7690100000.00</td>
    <td>0.00</td><td>7690100000.00</td><td>77.21</td><td>78.25</td>
  </tr>
  <tr>
    <td>050</td><td>अन्य विभाग</td><td>07</td><td>मानदेय</td>
    <td>1000.00</td><td>1000.00</td><td>500.00</td>
    <td>0.00</td><td>500.00</td><td>50.00</td><td>50.00</td>
  </tr>
</table></body></html>
"""

_DDO_EXP_HTML = """
<html><body><table>
  <tr><td colspan="6">Fin Year: 2025-2026 Upto Month: March</td></tr>
  <tr>
    <td>4166-निदेशक, बाल विकास एवं पुष्टाहार, उ0प्र0</td>
    <td>68795993466.00</td><td>53820187014.00</td><td>0.00</td>
    <td>53820187014.00</td><td>78.23</td>
  </tr>
</table></body></html>
"""


class _FakeKoshvaniSession:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.gets: list[str] = []

    def get(self, url: str, **_kwargs: Any) -> Any:
        self.gets.append(url)
        if url == koshvani.STATIC_URL:
            return SimpleNamespace(text=_HOME_HTML, raise_for_status=lambda: None)
        if url == koshvani.GRANT_OBJ_URL:
            return SimpleNamespace(text=_GRANT_OBJ_HTML, raise_for_status=lambda: None)
        if url == koshvani.DDO_EXP_URL:
            return SimpleNamespace(text=_DDO_EXP_HTML, raise_for_status=lambda: None)
        raise AssertionError(f"Unexpected URL: {url}")

    def post(self, url: str, **kwargs: Any) -> Any:
        assert url == koshvani.STATIC_URL
        self.posts.append(kwargs["data"])
        return SimpleNamespace(text=_HOME_HTML, raise_for_status=lambda: None)


def test_parse_grant_obj_carries_forward_grant_and_guards_redirect():
    with pytest.raises(LookupError):
        koshvani.parse_grant_obj_html("document.location.href = 'KoshvaniStatic.aspx'", fin_year="2025-2026")

    recs = koshvani.parse_grant_obj_html(
        _GRANT_OBJ_HTML, fin_year="2025-2026", grant_filter="049", object_filter="07"
    )
    assert len(recs) == 1
    r = recs[0]
    assert r.grant_or_hod == "049"
    assert r.department == "महिला एवं बाल कल्याण विभाग"
    assert r.expenditure_inr == 7690100000.0
    assert r.extras["exp_state_inr"] == 7690100000.0
    assert r.extras["exp_central_inr"] == 0.0
    assert r.extras["upto_month"] == "March"


def test_parse_ddo_exp_and_adapter_switches_fy(tmp_path: Path):
    adapter = koshvani.KoshvaniAdapter(report="grant_obj", grant_filter="049", object_filter="07")
    assert isinstance(adapter, TreasuryAdapter)

    sess = _FakeKoshvaniSession()
    tasks = adapter.seed_tasks(sess)
    assert [t.key for t in tasks] == ["2026-2027|grant_obj", "2025-2026|grant_obj"]

    recs = adapter.fetch_task(sess, tasks[1], pacer=PolitePacer(0.0))
    assert len(recs) == 1
    assert len(sess.posts) == 1
    assert sess.posts[0]["__EVENTTARGET"] == "ddlFinYear"
    assert sess.posts[0]["ddlFinYear"] == "2025-2026"

    ddo_recs = koshvani.parse_ddo_exp_html(_DDO_EXP_HTML, fin_year="2025-2026", ddo_filter="4166")
    assert len(ddo_recs) == 1
    assert ddo_recs[0].ddo_code == "4166"
    assert ddo_recs[0].utilization_pct == 78.23

    res = koshvani.harvest_koshvani(
        tmp_path,
        fin_years=["2025-2026"],
        grant_filter="049",
        object_filter="07",
        rate_limit_sec=0.0,
        session_factory=_FakeKoshvaniSession,
    )
    assert res["circuit_breaker_tripped"] is False
    assert (tmp_path / "MANIFEST.txt").exists()


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1" or os.environ.get("COMMONER_INDIA_EGRESS") != "1",
    reason="Set COMMONER_LIVE_TESTS=1 and COMMONER_INDIA_EGRESS=1 on an India IP to test Koshvani.",
)
def test_koshvani_live_grant049():
    sess = make_session(rate_limit_sec=0.0, verify=False, legacy_tls=True)
    _, fys = koshvani.init_session(sess)
    assert "2025-2026" in fys
    resp = sess.get(koshvani.GRANT_OBJ_URL, headers={"Referer": koshvani.STATIC_URL}, timeout=25)
    recs = koshvani.parse_grant_obj_html(resp.text, fin_year=fys[0], grant_filter="049", object_filter="07")
    assert len(recs) == 1
