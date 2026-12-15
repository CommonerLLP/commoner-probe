# SPDX-License-Identifier: MIT
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from commoner_probe import mp_wcdmis as mp
from commoner_probe.awc import AwcAdapter, AwcRecord
from commoner_probe.http_client import make_session
from commoner_probe.supervisor import validate_final_outputs

DIRECTORY_HTML = """
<html><body>
<form>
<input type="hidden" name="__VIEWSTATE" value="VS1" />
<input type="hidden" name="CasDivision_ClientState" value="" />
<table><tr>
  <th>Sl.No.</th><th>परियोजना</th><th>परियोजना कोड</th><th>सेक्टर</th>
  <th>सेक्टर कोड</th><th>ग्राम</th><th>ग्राम कोड</th><th>आंगनवाडी</th>
  <th>कार्यकर्ता</th><th>सहायिका</th><th>आंगनवाडी कोड</th>
</tr>
<tr>
  <td>1</td><td>नालछा</td><td>2343811</td><td>आली</td><td>234381113</td>
  <td>आली</td><td>475034</td><td>आली-01</td><td>सीमा</td><td>-</td><td>23438111323</td>
</tr>
<tr>
  <td>2</td><td>नालछा</td><td>2343811</td><td>आली</td><td>234381113</td>
  <td>आली</td><td>475034</td><td>आली-02</td><td></td><td>किरण</td><td>23438111324</td>
</tr></table>
</form></body></html>
"""

SEARCH_LIST_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS2" />
<table>
  <tr><th>Sl.No.</th><th>संभाग</th><th>जिला</th><th>परियोजना</th><th>सेक्टर</th><th>आंगनवाडी</th><th>कार्यकर्ता</th><th>Action</th></tr>
  <tr><td>1</td><td>इंदौर</td><td>धार</td><td>नालछा</td><td>बगडी</td><td>बांछनपुर 3</td><td>WORKER</td>
      <td><input type="image" name="ctl00$MainContent$gvList$ctl02$imgbtnview" /></td></tr>
</table></body></html>
"""

PROFILE_HTML = """
<html><body><table>
  <tr><td>आंगनवाडी़ कार्यकर्ता की जानकारी</td></tr>
  <tr><td>जन्म दिनांक  :20-अप्रैल-2000</td><td>नियुक्ति दिनांक  :15-सितम्बर-2025</td>
      <td>शैक्षणिक योग्यता  :स्नातक</td><td>प्रशिक्षण  :2</td></tr>
  <tr><td>आंगनवाडी़ सहायिका की जानकारी</td></tr>
  <tr><td>जन्म दिनांक  :07-दिसम्बर-2006</td><td>नियुक्ति दिनांक  :07-दिसम्बर-2006</td>
      <td>शैक्षणिक योग्यता  :निरक्षर</td><td>प्रशिक्षण  :0</td></tr>
  <tr><td>पोषाहार लाभार्थी</td></tr>
  <tr><td>श्रेणी</td><td>दर्ज</td><td>लाभार्थी</td></tr>
  <tr><td>6 मा.-3 वर्ष</td><td>12</td><td>10</td></tr>
  <tr><td>3-6 वर्ष</td><td>16</td><td>15</td></tr>
  <tr><td>पोषण स्थिति</td></tr>
  <tr><td>वजन लिये गये बच्चे</td><td>25</td></tr>
  <tr><td>सामान्य (हरे रंग के बच्चे)</td><td>21</td></tr>
  <tr><td>कम वजन (पीले रंग के बच्चे)</td><td>3</td></tr>
  <tr><td>अति कम वजन(नारंगी रंग के बच्चे)</td><td>1</td></tr>
  <tr><td>मूलभूत जानकारी</td></tr>
  <tr><td>भवन</td><td>किराये पर</td></tr>
  <tr><td>शौचालय</td><td>हाँ</td></tr>
  <tr><td>बच्चों के अनुकूल शौचालय</td><td>नहीं</td></tr>
  <tr><td>पेयजल</td><td>केवल हेंडपंप</td></tr>
  <tr><td>स्वास्थ्य सेवांये</td></tr>
  <tr><td>स्वास्थ्य केन्द्र  :बगड़ी</td><td>ए.एन.एम./MPW  :सकू</td></tr>
</table></body></html>
"""

MAP_POPULATED_HTML = '<script>var markers=[{"lat": "22.1234", "lng": "77.0987"}];</script>'
MAP_EMPTY_HTML = '<script>var markers=[{"lat": ""}];</script>'


def test_mp_adapters_satisfy_awc_port():
    assert isinstance(mp.MpDirectoryAdapter(), AwcAdapter)
    assert isinstance(mp.MpProfileAdapter(), AwcAdapter)


def test_parse_directory_zero_pii_and_include_pii():
    rows = mp.parse_directory_table(DIRECTORY_HTML, district="धार", district_code="1")
    assert len(rows) == 2
    assert isinstance(rows[0], AwcRecord)
    assert rows[0].state == "MP"
    assert rows[0].record_id == "23438111323"
    assert rows[0].extras["village_code"] == "475034"
    assert rows[0].extras["aww_filled"] is True
    assert rows[0].extras["sahayika_filled"] is False
    assert "aww_name" not in rows[0].extras
    assert rows[1].extras["aww_filled"] is False
    assert rows[1].extras["sahayika_filled"] is True

    pii_rows = mp.parse_directory_table(DIRECTORY_HTML, include_pii=True)
    assert pii_rows[0].extras["aww_name"] == "सीमा"
    assert pii_rows[1].extras["sahayika_name"] == "किरण"


def test_parse_directory_missing_header_raises():
    with pytest.raises(LookupError):
        mp.parse_directory_table("<html><table><tr><th>Other</th></tr></table></html>")


def test_parse_profile_html_and_anomalies():
    prof = mp.parse_profile_html(PROFILE_HTML)
    assert prof["aww_appt_date"] == "15-सितम्बर-2025"
    assert prof["sahayika_dob"] == prof["sahayika_appt_date"] == "07-दिसम्बर-2006"
    assert prof["beneficiaries_enrolled_total"] == 28
    assert prof["beneficiaries_actual_total"] == 25
    assert prof["weighed_children"] == 25
    assert prof["sam_orange"] == 1
    assert prof["building"] == "किराये पर"
    assert prof["drinking_water"] == "केवल हेंडपंप"
    assert prof["health_centre_present"] is True


def test_parse_profile_html_missing_sections_raises():
    with pytest.raises(LookupError):
        mp.parse_profile_html("<html><body><p>empty</p></body></html>")


def test_parse_map_coords():
    assert mp.parse_map_coords(MAP_POPULATED_HTML) == (22.1234, 77.0987)
    assert mp.parse_map_coords("new google.maps.LatLng(23.5, 78.25)") == (23.5, 78.25)
    assert mp.parse_map_coords(MAP_EMPTY_HTML) == (None, None)


class _FakeMpSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def get(self, url: str, **_kwargs):
        self.calls.append(("GET", url))
        if "ProfileAwcViewOnMap" in url:
            return SimpleNamespace(status_code=200, text=MAP_POPULATED_HTML, raise_for_status=lambda: None)
        if "awcCodeDownload" in url:
            return SimpleNamespace(
                status_code=200,
                text='<input type="hidden" name="__VIEWSTATE" value="V0" />',
                raise_for_status=lambda: None,
            )
        return SimpleNamespace(
            status_code=200,
            text='<input type="hidden" name="__VIEWSTATE" value="VS0" />',
            raise_for_status=lambda: None,
        )

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url))
        if url.endswith("/GetDivision"):
            return SimpleNamespace(status_code=200, json=lambda: {"d": [{"value": "2", "name": "नर्मदापुरम"}]}, raise_for_status=lambda: None)
        if url.endswith("/GetDistrict"):
            return SimpleNamespace(status_code=200, json=lambda: {"d": [{"value": "22", "name": "हरदा (Harda)"}]}, raise_for_status=lambda: None)
        if url.endswith("/GetProject"):
            return SimpleNamespace(status_code=200, json=lambda: {"d": [{"value": "2344801", "name": "हरदा नवीन"}]}, raise_for_status=lambda: None)
        if url.endswith("/GetSector"):
            return SimpleNamespace(status_code=200, json=lambda: {"d": [{"value": "234480103", "name": "हरदा शहरी - 1"}]}, raise_for_status=lambda: None)
        if "awcCodeDownload" in url:
            return SimpleNamespace(status_code=200, text=DIRECTORY_HTML, raise_for_status=lambda: None)
        data = kwargs.get("data") or {}
        if "ctl00$MainContent$gvList$ctl02$imgbtnview.x" in data:
            return SimpleNamespace(status_code=200, text=PROFILE_HTML, raise_for_status=lambda: None)
        return SimpleNamespace(status_code=200, text=SEARCH_LIST_HTML, raise_for_status=lambda: None)


def test_run_directory_and_profile_harvest_end_to_end(tmp_path: Path):
    dir_out = tmp_path / "dir"
    res_dir = mp.run_directory_harvest(
        dir_out, only_district="Harda", workers=1, rate_limit_sec=0.0, session_factory=_FakeMpSession
    )
    assert res_dir["summary"]["complete"] == 1
    assert res_dir["validation"]["rows"] == 2
    assert res_dir["validation"]["corrupt"] == 0
    assert (dir_out / "MANIFEST.txt").is_file()

    prof_out = tmp_path / "prof"
    res_prof = mp.run_profile_harvest(
        prof_out,
        only_district="Harda",
        workers=1,
        rate_limit_sec=0.0,
        with_map=True,
        session_factory=_FakeMpSession,
    )
    assert res_prof["summary"]["complete"] == 1
    val = validate_final_outputs(prof_out / "sectors", id_field="record_id")
    assert val["rows"] == 1
    assert val["corrupt"] == 0
    gz_files = list((prof_out / "sectors").glob("*.jsonl.gz"))
    with gzip.open(gz_files[0], "rt", encoding="utf-8") as fh:
        row = json.loads(fh.readline())
    assert row["state"] == "MP"
    assert row["lat"] == 22.1234 and row["lon"] == 77.0987
    assert row["extras"]["weighed_children"] == 25


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1",
    reason="set COMMONER_LIVE_TESTS=1 to run live source checks",
)
def test_live_mp_harda_positive_control():
    sess = make_session(rate_limit_sec=0.5)
    divs = mp.list_divisions(sess)
    div = next(d for d in divs if "नर्मदापुरम" in d["name"])
    dists = mp.list_districts(sess, div["value"])
    dist = next(d for d in dists if "हरदा" in d["name"])
    projs = mp.list_projects(sess, div["value"], dist["value"])
    assert len(projs) == 5
    rows = mp.fetch_project_directory(sess, div, dist, projs[0])
    assert len(rows) > 50
    vcode = rows[0].extras["village_code"]
    assert vcode.isdigit() and len(vcode) == 6
