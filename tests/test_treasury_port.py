# SPDX-License-Identifier: MIT
from __future__ import annotations

import ssl
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from commoner_probe import http_client
from commoner_probe.supervisor import PolitePacer, Task
from commoner_probe.treasury import TreasuryAdapter, TreasuryRecord, run_treasury_harvest


def test_treasury_record_to_dict_canonical_shape():
    rec = TreasuryRecord(
        state="HP",
        record_id="2025|239|11977",
        fin_year="2025",
        grant_or_hod="239",
        department="DIRECTOR WOMEN AND CHILD DEVELOPMENT",
        major_head="2235",
        minor_head="102",
        object_head="99",
        object_name="HONORARIUM",
        hoa="19-2235-02-102-05-C90N-99-P-V-HONORARIUM",
        ddo_code="CTO00-401",
        ddo_name="DISTT PROGRAMME OFFICER(HQ) WCD SHIMLA",
        budget_inr=918825400.0,
        allotment_inr=918825400.0,
        expenditure_inr=530705925.0,
        balance_inr=388119475.0,
        utilization_pct=57.76,
        source_url="https://himkosh.nic.in/eHPOLTIS/PublicReports/wfrmHODAllocation.aspx",
        extras={"funding_share": "C90N"},
    )
    d = rec.to_dict()
    assert d["state"] == "HP"
    assert d["major_head"] == "2235"
    assert d["expenditure_inr"] == 530705925.0
    assert d["extras"]["funding_share"] == "C90N"


def test_legacy_tls_option_applied_on_ssl_context():
    ctx = http_client._tls_context(True, None, legacy_tls=True)
    assert ctx is not None
    expected_flag = getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    assert (ctx.options & expected_flag) == expected_flag

    sess = http_client.StdlibSession(rate_limit_sec=0.0, legacy_tls=True)
    assert sess._ssl_context is not None
    assert (sess._ssl_context.options & expected_flag) == expected_flag


class _SyntheticTreasuryAdapter:
    state = "TEST"
    source_url = "https://example.org/treasury"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def seed_tasks(self, session: Any, *, fin_years: Any = None) -> list[Task]:  # noqa: ARG002
        return [Task(key="2025|a", payload={"fy": "2025"}), Task(key="2025|b", payload={"fy": "2025"})]

    def fetch_task(
        self, session: Any, task: Task, *, pacer: PolitePacer | None = None  # noqa: ARG002
    ) -> list[TreasuryRecord]:
        if self.fail:
            raise RuntimeError("boom")
        return [
            TreasuryRecord(
                state=self.state,
                record_id=task.key,
                fin_year="2025",
                grant_or_hod="239",
                department="WCD",
                allotment_inr=100.0,
                expenditure_inr=60.0,
            )
        ]


def test_run_treasury_harvest_writes_manifest_and_trips_breaker(tmp_path: Path):
    adapter = _SyntheticTreasuryAdapter()
    assert isinstance(adapter, TreasuryAdapter)

    out_ok = tmp_path / "ok"
    res_ok = run_treasury_harvest(
        adapter,
        out_ok,
        workers=1,
        rate_limit_sec=0.0,
        session_factory=lambda: SimpleNamespace(),
    )
    assert res_ok["circuit_breaker_tripped"] is False
    assert (out_ok / "MANIFEST.txt").exists()
    manifest = (out_ok / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "slices/" in manifest

    out_fail = tmp_path / "fail"
    res_fail = run_treasury_harvest(
        _SyntheticTreasuryAdapter(fail=True),
        out_fail,
        workers=1,
        rate_limit_sec=0.0,
        circuit_breaker_threshold=2,
        session_factory=lambda: SimpleNamespace(),
    )
    assert res_fail["circuit_breaker_tripped"] is True


def test_run_treasury_harvest_refunds_the_attempts_a_stall_cost(tmp_path: Path):
    """The default stops at the first confirmed stall, without retiring tasks."""
    res = run_treasury_harvest(
        _SyntheticTreasuryAdapter(fail=True),
        tmp_path / "fail",
        workers=1,
        rate_limit_sec=0.0,
        circuit_breaker_threshold=2,
        session_factory=lambda: SimpleNamespace(),
    )
    assert res["circuit_breaker_tripped"] is True
    assert res["summary"]["failed"] == 0
    assert res["summary"]["attempts"] == 0
