from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from commoner_probe import bihar_aangan as ba
from commoner_probe.awc import AwcAdapter
from commoner_probe.validate import validate_corpus


class _FakeResp:
    def __init__(self, body: str | bytes, *, status_code: int = 200, url: str = "") -> None:
        self.status_code = status_code
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        self.url = url

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, routes: dict[str, str | bytes], *, redirects: dict[str, str] | None = None) -> None:
        self.routes = routes
        self.redirects = redirects or {}
        self.calls: list[str] = []

    def get(self, url: str, timeout: int = 30) -> _FakeResp:  # noqa: ARG002
        self.calls.append(url)
        if url in self.routes:
            return _FakeResp(self.routes[url], url=self.redirects.get(url, url))
        raise AssertionError(f"Unexpected URL requested: {url}")


DISTRICT_XML = """<?xml version="1.0" encoding="utf-8"?>
<ArrayOfMobDistrict xmlns="http://icdsaangan.bihar.gov.in/">
  <MobDistrict><District>SAHARSA</District><District_Code>214</District_Code></MobDistrict>
  <MobDistrict><District>ARARIA</District><District_Code>209</District_Code></MobDistrict>
</ArrayOfMobDistrict>
"""

PROJECT_XML = """<?xml version="1.0" encoding="utf-8"?>
<ArrayOfMobProject xmlns="http://icdsaangan.bihar.gov.in/">
  <MobProject>
    <Project_Name>Kahara Urban</Project_Name>
    <Project_Name_hn>NA</Project_Name_hn>
    <Project_Code>1021403</Project_Code>
    <DistCode>214</DistCode>
  </MobProject>
</ArrayOfMobProject>
"""

SECTOR_XML = """<?xml version="1.0" encoding="utf-8"?>
<ArrayOfMobSector xmlns="http://icdsaangan.bihar.gov.in/">
  <MobSector>
    <SectorCode>130</SectorCode>
    <SectorName>S03</SectorName>
    <SectorName_Hn>NA</SectorName_Hn>
    <Project_Code>1021403</Project_Code>
    <DistCode>214</DistCode>
  </MobSector>
</ArrayOfMobSector>
"""

GIS_XML = """<?xml version="1.0" encoding="utf-8"?>
<ArrayOfMapAanganbadi xmlns="http://icdsaangan.bihar.gov.in/">
  <MapAanganbadi>
    <AWC_Code>10214030301</AWC_Code>
    <AWCName>TEST CENTRE</AWCName>
    <AWCType>AWC</AWCType>
    <SectorName>S03</SectorName>
    <WaterFaceAvl>Yes</WaterFaceAvl>
    <ProjectName>Kahara Urban</ProjectName>
    <DistrictName>SAHARSA</DistrictName>
    <Active>Yes</Active>
    <Latitude>25.8801</Latitude>
    <Longitude>86.6002</Longitude>
    <Building_Img>/AANGAN/Uploads/b1.jpeg</Building_Img>
    <SevikaPic>/AANGAN/Uploads/s1.jpeg</SevikaPic>
    <SahayikaPic>/AANGAN/Uploads/h1.jpeg</SahayikaPic>
    <SevikaMobileNo>9999900001</SevikaMobileNo>
  </MapAanganbadi>
  <MapAanganbadi>
    <AWC_Code>10214030302</AWC_Code>
    <AWCName>BAD COORD</AWCName>
    <AWCType>Mini</AWCType>
    <SectorName>S03</SectorName>
    <WaterFaceAvl>No</WaterFaceAvl>
    <ProjectName>Kahara Urban</ProjectName>
    <DistrictName>SAHARSA</DistrictName>
    <Active>No</Active>
    <Latitude>0</Latitude>
    <Longitude>0</Longitude>
    <SevikaMobileNo>9999900002</SevikaMobileNo>
  </MapAanganbadi>
</ArrayOfMapAanganbadi>
"""

SURVEY_HTML = """
<table id="ctl00_MainContent_GVDST">
  <tr>
    <th>Sl. No.</th><th>District</th><th>Total AWC</th>
    <th>Completed AWC</th><th>Government AWC</th><th>Rented AWC</th>
  </tr>
  <tr><td>1</td><td>ARARIA</td><td>2,806</td><td>2,806</td><td>1,000</td><td>1,806</td></tr>
  <tr><td>2</td><td>SAHARSA</td><td>112,076</td><td>112,087</td><td>41,865</td><td>70,222</td></tr>
  <tr><td></td><td>Total</td><td>114,882</td><td>114,893</td><td>42,865</td><td>72,028</td></tr>
</table>
"""

DUP_DISTRICT_HTML = """
<table id="ctl00_MainContent_GVDST">
  <tr><th>Sl. No.</th><th>District</th><th>Total AWC</th><th>Active AWC</th></tr>
  <tr><td>1</td><td>ARARIA</td><td>2806</td><td>2806</td></tr>
  <tr><td>2</td><td>ARARIA</td><td>2806</td><td>2806</td></tr>
  <tr><td>3</td><td>SAHARSA</td><td>2100</td><td>2090</td></tr>
  <tr><td></td><td>Total</td><td>7712</td><td>7702</td></tr>
</table>
"""

HOLLOW_BUILDING_HTML = """
<table id="ctl00_MainContent_GVDST">
  <tr><th>Sl. No.</th><th>District</th><th>Total AWC</th><th>Own Building Yes</th><th>Own Building No</th></tr>
  <tr><td>1</td><td>ARARIA</td><td>0</td><td>0</td><td>0</td></tr>
  <tr><td>2</td><td>SAHARSA</td><td>0</td><td>0</td><td>0</td></tr>
</table>
"""


def test_adapter_conforms_to_awc_protocol():
    assert isinstance(ba.BiharAanganGisAdapter(), AwcAdapter)


def test_parse_gis_xml_strips_pii_by_default_and_checks_bihar_bounds():
    records = ba.parse_gis_xml(
        GIS_XML,
        district_code="214",
        project_code="1021403",
        sector_code="130",
    )
    assert len(records) == 2
    first, second = records
    assert first.state == "BR"
    assert first.awc_code == "10214030301"
    assert first.extras["valid_bihar_coord"] is True
    assert first.extras["water_facility"] == "Yes"
    assert "sevika_mobile" not in first.extras
    assert "9999900001" not in json.dumps(first.to_dict())

    assert second.extras["awc_type"] == "Mini"
    assert second.extras["valid_bihar_coord"] is False
    assert "sevika_mobile" not in second.extras

    with_pii = ba.parse_gis_xml(GIS_XML, include_pii=True)
    assert with_pii[0].extras["sevika_mobile"] == "9999900001"


def test_asmx_list_helpers_use_exact_distcode_parameter():
    routes = {
        f"{ba.ASMX_BASE_URL}/DistrictList": DISTRICT_XML,
        f"{ba.ASMX_BASE_URL}/ProjectList?DistCode=214": PROJECT_XML,
        f"{ba.ASMX_BASE_URL}/SectorList?DistCode=214&ProjectCode=1021403": SECTOR_XML,
    }
    session = _FakeSession(routes)
    adapter = ba.BiharAanganGisAdapter()
    tasks = adapter.seed_tasks(session, only_district="SAHARSA")
    assert len(tasks) == 1
    assert tasks[0].key == "214|1021403|130"


def test_run_gis_harvest_writes_atomic_gz_and_manifests(tmp_path: Path):
    routes = {
        f"{ba.ASMX_BASE_URL}/DistrictList": DISTRICT_XML,
        f"{ba.ASMX_BASE_URL}/ProjectList?DistCode=214": PROJECT_XML,
        f"{ba.ASMX_BASE_URL}/SectorList?DistCode=214&ProjectCode=1021403": SECTOR_XML,
        f"{ba.ASMX_BASE_URL}/ViewAanganwadiOnGISMap?DistrictCode=214&ProjectCode=1021403&SectorCode=130": GIS_XML,
    }
    res = ba.run_gis_harvest(
        tmp_path,
        only_district="214",
        workers=1,
        rate_limit_sec=0.0,
        session_factory=lambda: _FakeSession(routes),
    )
    assert res["summary"]["complete"] == 1
    assert res["manifest_path"].is_file()
    assert res["manifest_jsonl_path"].is_file()
    manifest_rows = [
        json.loads(line)
        for line in res["manifest_jsonl_path"].read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(manifest_rows) == 1
    assert manifest_rows[0]["rows"] == 2
    gz_path = tmp_path / manifest_rows[0]["file"]
    assert hashlib.sha256(gz_path.read_bytes()).hexdigest() == manifest_rows[0]["sha256"]
    with gzip.open(gz_path, "rt", encoding="utf-8") as handle:
        content = handle.read()
    assert "9999900001" not in content
    assert validate_corpus(tmp_path) is True


def test_parse_survey_status_report_reconciles_and_flags_negative_incomplete():
    parsed = ba.parse_survey_status_report(SURVEY_HTML)
    totals = parsed["totals"]
    assert totals["government_awc"] + totals["rented_awc"] == totals["completed_awc"]
    assert totals["completed_awc"] == 114893
    assert parsed["incompleted_discrepancy"] == -11
    assert parsed["has_negative_incomplete"] is True
    assert len(parsed["mismatches"]) == 1
    assert parsed["mismatches"][0]["district"] == "SAHARSA"


def test_parse_survey_status_report_raises_on_missing_table():
    with pytest.raises(LookupError):
        ba.parse_survey_status_report("<html><body>empty</body></html>")


def test_duplicate_district_and_hollow_table_guards():
    dup_page = ba.parse_public_report_page(DUP_DISTRICT_HTML, url="https://example/DstWiseTotAWC.aspx")
    assert dup_page["duplicate_keys"] == ["ARARIA"]
    assert dup_page["verdict"] == "populated"

    hollow_page = ba.parse_public_report_page(HOLLOW_BUILDING_HTML, url="https://example/BuildingStatus.aspx")
    assert hollow_page["hollow"] is True
    assert hollow_page["verdict"] == "hollow-zeros"

    nearly_hollow_html = """
    <table id="ctl00_MainContent_gvData">
      <tr><th>Sl. No.</th><th>District</th><th>Project</th><th>Total AWC</th><th>April</th></tr>
      """ + "".join(
        f"<tr><td>{i}.</td><td>D{i}</td><td>P{i}</td><td>100</td><td>{1 if i == 1 else 0}</td></tr>"
        for i in range(1, 26)
    ) + "<tr><td></td><td></td><td>Total :</td><td>2500</td><td>1</td></tr></table>"
    nearly = ba.parse_public_report_page(nearly_hollow_html, url="https://example/DstWiseVoucherDetails.aspx")
    assert nearly["hollow"] is False
    assert nearly["zero_row_fraction"] == 0.96
    assert nearly["verdict"] == "nearly-hollow"


def test_discover_and_crawl_public_reports(tmp_path: Path):
    menu_html = """
    <html><body>
      <a href="../eAccount/AWCSurveyStatusReport.aspx">Survey Status</a>
      <a href="../eAccount/DstWiseTotAWC.aspx">AWC List</a>
      <a href="Login.aspx">Login</a>
      <a href="../eAccount/ContactUs.aspx">Help</a>
    </body></html>
    """
    routes = {
        ba.DEFAULT_MENU_URL: menu_html,
        f"{ba.BASE_URL}/eAccount/AWCSurveyStatusReport.aspx": SURVEY_HTML,
        f"{ba.BASE_URL}/eAccount/DstWiseTotAWC.aspx": DUP_DISTRICT_HTML,
    }
    res = ba.crawl_public_reports(
        tmp_path,
        session=_FakeSession(routes, redirects={ba.DEFAULT_MENU_URL: ba.DEFAULT_MENU_BASE_URL}),
        rate_limit_sec=0.0,
    )
    assert len(res["pages"]) == 2
    assert (tmp_path / "tables" / "eAccount__AWCSurveyStatusReport.aspx.csv").is_file()
    assert (tmp_path / "tables" / "eAccount__DstWiseTotAWC.aspx.csv").is_file()
    assert res["manifest_jsonl_path"].is_file()
    assert res["manifest_path"].is_file()
    rows = [json.loads(line) for line in res["manifest_jsonl_path"].read_text().splitlines() if line.strip()]
    dup_entry = next(r for r in rows if r["slug"] == "eAccount__DstWiseTotAWC.aspx")
    assert dup_entry["duplicate_keys"] == ["ARARIA"]
    assert validate_corpus(tmp_path) is True


def test_parse_survey_status_report_ignores_incompleted_before_completed():
    reordered_html = """
    <table id="ctl00_MainContent_gvData">
      <tr>
        <th>Sl. No.</th><th>District</th><th>Total AWC</th>
        <th>Incompleted AWC</th><th>Completed AWC</th>
        <th>Government AWC</th><th>Rented AWC</th>
      </tr>
      <tr><td>1.</td><td>PATNA</td><td>100</td><td>10</td><td>90</td><td>40</td><td>50</td></tr>
      <tr><td></td><td>Total :</td><td>100</td><td>10</td><td>90</td><td>40</td><td>50</td></tr>
    </table>
    """
    parsed = ba.parse_survey_status_report(reordered_html)
    row = parsed["districts"][0]
    assert row["completed_awc"] == 90
    assert row["incompleted_computed"] == 10
    assert row["incompleted_printed"] == 10
    assert parsed["mismatches"] == []


def test_crawl_public_reports_omits_pii_html_by_default(tmp_path: Path):
    menu_html = '<html><body><a href="../eAccount/PiiReport.aspx">PII Report</a></body></html>'
    pii_html = """
    <table id="ctl00_MainContent_gvData">
      <tr><th>Sl. No.</th><th>District</th><th>SevikaMobileNo</th></tr>
      <tr><td>1.</td><td>SAHARSA</td><td>9876543210</td></tr>
    </table>
    """
    routes = {
        ba.DEFAULT_MENU_URL: menu_html,
        f"{ba.BASE_URL}/eAccount/PiiReport.aspx": pii_html,
    }
    fake = _FakeSession(routes, redirects={ba.DEFAULT_MENU_URL: ba.DEFAULT_MENU_BASE_URL})

    out_clean = tmp_path / "clean"
    res_clean = ba.crawl_public_reports(out_clean, session=fake, rate_limit_sec=0.0, include_pii=False)
    assert res_clean["pages"][0]["html_file"] == ""
    assert not (out_clean / "html" / "eAccount__PiiReport.aspx.html").exists()
    for p in out_clean.rglob("*"):
        if p.is_file():
            assert "9876543210" not in p.read_text(encoding="utf-8", errors="ignore")
    assert validate_corpus(out_clean) is True

    out_pii = tmp_path / "with_pii"
    res_pii = ba.crawl_public_reports(out_pii, session=fake, rate_limit_sec=0.0, include_pii=True)
    assert res_pii["pages"][0]["html_file"] == "html/eAccount__PiiReport.aspx.html"
    assert (out_pii / "html" / "eAccount__PiiReport.aspx.html").is_file()


def test_crawl_public_reports_and_cli_forward_user_agent(tmp_path: Path, monkeypatch):
    seen_ua: list[str | None] = []
    menu_html = "<html><body></body></html>"

    def _fake_make_session(*, rate_limit_sec=0.0, user_agent=None, verify=True):
        seen_ua.append(user_agent)
        return _FakeSession({ba.DEFAULT_MENU_URL: menu_html}, redirects={ba.DEFAULT_MENU_URL: ba.DEFAULT_MENU_BASE_URL})

    monkeypatch.setattr(ba, "make_session", _fake_make_session)
    ba.crawl_public_reports(tmp_path / "direct", user_agent="Mozilla/5.0 Direct", rate_limit_sec=0.0)
    rc = ba.main(["reports", "--out", str(tmp_path / "cli"), "--user-agent", "Mozilla/5.0 CLI"])
    assert rc == 0
    assert seen_ua == ["Mozilla/5.0 Direct", "Mozilla/5.0 CLI"]
