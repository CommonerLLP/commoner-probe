# SPDX-License-Identifier: MIT
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from commoner_probe import aspnet
from commoner_probe.awc import AwcAdapter, AwcRecord, run_awc_harvest
from commoner_probe.supervisor import PolitePacer, Task


def test_awc_record_to_dict_canonical_shape():
    rec = AwcRecord(
        state="MP",
        record_id="23438111323",
        awc_code="23438111323",
        awc_name="आली-01",
        district="धार",
        district_code="1",
        project="नालछा",
        project_code="2343811",
        sector="आली",
        sector_code="234381113",
        lat=22.1,
        lon=75.2,
        source_url="https://mpwcdmis.gov.in/awcCodeDownload.aspx",
        extras={"village_code": "475034"},
    )
    d = rec.to_dict()
    assert d["state"] == "MP"
    assert d["lat"] == 22.1 and d["lon"] == 75.2
    assert d["extras"]["village_code"] == "475034"


def test_aspnet_helpers_for_cascades_and_asmx():
    assert aspnet.client_state("22", "Harda") == "22:::Harda"

    html_doc = (
        '<input type="hidden" name="__VIEWSTATE" value="VS1" />'
        '<input type="hidden" name="Cas_ClientState" value="1:::A" />'
        '<input type="text" name="txtSearch" value="abc" />'
        '<select name="ddlA"><option value="01">One</option></select>'
        '<select name="ddlEmpty"></select>'
    )
    inputs = aspnet.all_inputs(html_doc)
    assert inputs["__VIEWSTATE"] == "VS1"
    assert inputs["Cas_ClientState"] == "1:::A"
    assert inputs["txtSearch"] == "abc"

    kept = aspnet.postback_fields(html_doc, "ddlA")
    assert kept["ddlEmpty"] == ""

    dropped = aspnet.postback_fields(html_doc, "ddlA", drop_empty_selects=True)
    assert "ddlEmpty" not in dropped
    assert dropped["ddlA"] == "01"

    called: list[tuple[str, dict[str, Any]]] = []

    def _post(url: str, **kwargs: Any):
        called.append((url, kwargs["json"]))
        return SimpleNamespace(json=lambda: {"d": [{"value": "1", "name": "Div"}]})

    sess = SimpleNamespace(post=_post)
    out = aspnet.asmx_call(sess, "https://example.org/svc.asmx/", "GetDivision", {"k": "v"})
    assert out == [{"value": "1", "name": "Div"}]
    assert called[0][0] == "https://example.org/svc.asmx/GetDivision"


class _SyntheticAwcAdapter:
    state = "TEST"
    source_url = "https://example.org/awc"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:  # noqa: ARG002
        return [Task(key="t1", payload={"id": "1"}), Task(key="t2", payload={"id": "2"})]

    def fetch_task(
        self, session: Any, task: Task, *, pacer: PolitePacer | None = None  # noqa: ARG002
    ) -> list[AwcRecord]:
        if self.fail:
            raise RuntimeError("boom")
        return [
            AwcRecord(
                state=self.state,
                record_id=task.key,
                awc_code=task.key,
                awc_name=f"Centre {task.key}",
                district="D1",
                district_code="01",
                project="P1",
                project_code="0101",
                sector="S1",
                sector_code="010101",
                source_url=self.source_url,
            )
        ]


def test_run_awc_harvest_port_and_circuit_breaker(tmp_path: Path):
    good = _SyntheticAwcAdapter()
    assert isinstance(good, AwcAdapter)

    res = run_awc_harvest(
        good, tmp_path / "ok", workers=1, rate_limit_sec=0.0, session_factory=lambda: object()
    )
    assert res["summary"]["complete"] == 2
    assert res["validation"]["rows"] == 2
    assert res["circuit_breaker_tripped"] is False
    assert (tmp_path / "ok" / "MANIFEST.txt").is_file()

    bad = _SyntheticAwcAdapter(fail=True)
    res_bad = run_awc_harvest(
        bad,
        tmp_path / "fail",
        workers=1,
        rate_limit_sec=0.0,
        circuit_breaker_threshold=2,
        session_factory=lambda: object(),
    )
    assert res_bad["circuit_breaker_tripped"] is True


def test_run_awc_harvest_refunds_the_attempts_a_stall_cost(tmp_path: Path):
    """The default stops at the first confirmed stall, without retiring tasks."""
    res = run_awc_harvest(
        _SyntheticAwcAdapter(fail=True),
        tmp_path / "fail",
        workers=1,
        rate_limit_sec=0.0,
        circuit_breaker_threshold=2,
        session_factory=lambda: object(),
    )
    assert res["circuit_breaker_tripped"] is True
    assert res["summary"]["failed"] == 0
    assert res["summary"]["attempts"] == 0
