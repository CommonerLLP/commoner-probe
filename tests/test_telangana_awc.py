# SPDX-License-Identifier: MIT
from __future__ import annotations

import gzip
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from commoner_probe import telangana_awc as tg
from commoner_probe.awc import AwcAdapter, AwcRecord
from commoner_probe.http_client import StdlibSession, make_session
from commoner_probe.supervisor import validate_final_outputs

INIT_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS_INIT" />
<input id="RadioButtonList1_0" type="radio" name="RadioButtonList1" value="2" />
<input id="RadioButtonList1_1" type="radio" name="RadioButtonList1" value="1" />
</body></html>
"""

DIST_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS_DIST" />
<input id="RadioButtonList1_1" type="radio" name="RadioButtonList1" value="1" checked="checked" />
<select name="ddlDistrict">
  <option value="0">Select</option>
  <option value="01">ADILABAD</option>
</select>
<select name="ddlProject"></select>
<select name="ddlSector"></select>
</body></html>
"""

PROJ_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS_PROJ" />
<select name="ddlDistrict"><option value="01">ADILABAD</option></select>
<select name="ddlProject"><option value="0">Select</option><option value="0101">ADILABAD(U)</option></select>
<select name="ddlSector"></select>
</body></html>
"""

SEC_HTML = """
<html><body>
<input type="hidden" name="__VIEWSTATE" value="VS_SEC" />
<select name="ddlDistrict"><option value="01">ADILABAD</option></select>
<select name="ddlProject"><option value="0101">ADILABAD(U)</option></select>
<select name="ddlSector"><option value="0">Select</option><option value="010101">ANKOLI</option></select>
</body></html>
"""

RESULT_HTML = SEC_HTML + """
<table>
  <tr><td><span id="DataList1_lblAWCID_0">1901064</span></td></tr>
  <tr><td><span id="DataList1_lblAWCName_0">Ankapur</span></td></tr>
  <tr><td><img id="DataList1_Image1_0" src="https://icds.tgwdcw.in/AWC_Images/1901064_18052023122419_Ankapur.jpeg" /></td></tr>
  <tr><td><a href="https://www.google.com/maps/dir/?api=1&origin=Current+Location&destination=19.5999,78.5752" id="DataList1_A1_0">View Location</a></td></tr>
  <tr><td><span id="DataList1_lblAWCID_1">1901002</span></td></tr>
  <tr><td><span id="DataList1_lblAWCName_1">Ankoli-I</span></td></tr>
  <tr><td><img id="DataList1_Image1_1" src="https://icds.tgwdcw.in/AWC_Images/1901002_no_ts.jpeg" /></td></tr>
</table>
"""


def test_telangana_adapter_satisfies_awc_port():
    assert isinstance(tg.TelanganaLocatorAdapter(), AwcAdapter)


def test_parse_photo_timestamp():
    assert tg.parse_photo_timestamp(
        "https://icds.tgwdcw.in/AWC_Images/1901064_18052023122419_Ankapur.jpeg"
    ) == "18052023122419"
    assert tg.parse_photo_timestamp("https://icds.tgwdcw.in/AWC_Images/1901002_no_ts.jpeg") == ""


def test_parse_awc_cards_with_and_without_gps():
    rows = tg.parse_awc_cards(
        RESULT_HTML,
        district="ADILABAD",
        district_code="01",
        project="ADILABAD(U)",
        project_code="0101",
        sector="ANKOLI",
        sector_code="010101",
    )
    assert len(rows) == 2
    assert isinstance(rows[0], AwcRecord)
    assert rows[0].state == "TG"
    assert rows[0].record_id == "010101|1901064"
    assert rows[0].awc_name == "Ankapur"
    assert rows[0].extras["photo_timestamp_raw"] == "18052023122419"
    assert (rows[0].lat, rows[0].lon) == (19.5999, 78.5752)
    assert rows[1].record_id == "010101|1901002"
    assert rows[1].extras["photo_timestamp_raw"] == ""
    assert (rows[1].lat, rows[1].lon) == (None, None)


class _FakeTgSession:
    def __init__(self) -> None:
        self.targets: list[str] = []

    def get(self, _url: str, **_kwargs):
        return SimpleNamespace(status_code=200, text=INIT_HTML, raise_for_status=lambda: None)

    def post(self, _url: str, **kwargs):
        target = (kwargs.get("data") or {}).get("__EVENTTARGET", "")
        self.targets.append(target)
        if target == "RadioButtonList1$1":
            body = DIST_HTML
        elif target == "ddlDistrict":
            body = PROJ_HTML
        elif target == "ddlProject":
            body = SEC_HTML
        elif target == "ddlSector":
            body = RESULT_HTML
        else:
            body = INIT_HTML
        return SimpleNamespace(status_code=200, text=body, raise_for_status=lambda: None)


def test_telangana_client_enforces_mode_postback_and_harvests(tmp_path: Path):
    client = tg.TelanganaAwcClient(session=_FakeTgSession())
    assert client.list_districts() == [("01", "ADILABAD")]
    assert client.session.targets == ["RadioButtonList1$1"]

    res = tg.run_locator_harvest(
        tmp_path, only_district="ADILABAD", workers=1, rate_limit_sec=0.0, session_factory=_FakeTgSession
    )
    assert res["summary"]["complete"] == 1
    assert res["validation"]["rows"] == 2
    assert (tmp_path / "MANIFEST.txt").is_file()
    gz = next((tmp_path / "sectors").glob("*.jsonl.gz"))
    with gzip.open(gz, "rt", encoding="utf-8") as fh:
        first = json.loads(fh.readline())
    assert first["state"] == "TG"
    assert (first["lat"], first["lon"]) == (19.5999, 78.5752)
    assert validate_final_outputs(tmp_path / "sectors", id_field="record_id")["corrupt"] == 0


def test_stdlib_session_persists_cookies_across_requests(monkeypatch):
    class _CookieHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/set":
                self.send_response(200)
                self.send_header("Set-Cookie", "sid=abc123; Path=/")
                self.end_headers()
                self.wfile.write(b"set")
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write((self.headers.get("Cookie") or "").encode("utf-8"))

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), _CookieHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr("commoner_probe.http_client.is_safe_url", lambda _url: True)
        sess = StdlibSession(rate_limit_sec=0.0)
        port = server.server_address[1]
        sess.get(f"http://127.0.0.1:{port}/set", respect_robots=False)
        resp = sess.get(f"http://127.0.0.1:{port}/check", respect_robots=False)
        assert "sid=abc123" in resp.text
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1",
    reason="set COMMONER_LIVE_TESTS=1 to run live source checks",
)
def test_live_telangana_adilabad_ankoli_positive_control():
    client = tg.TelanganaAwcClient(session=make_session(rate_limit_sec=0.5))
    dists = client.list_districts()
    assert len(dists) >= 33
    d_item = next(d for d in dists if d[0] == "01")
    projs = client.list_projects(d_item[0])
    p_item = next(p for p in projs if p[0] == "0101")
    secs = client.list_sectors(d_item[0], p_item[0])
    s_item = next(s for s in secs if s[0] == "010101")
    rows = client.fetch_sector_awcs(d_item, p_item, s_item)
    assert len(rows) >= 20
    ankapur = next(r for r in rows if r.awc_code == "1901064")
    assert ankapur.awc_name == "Ankapur"
    assert (ankapur.lat, ankapur.lon) == (19.5999, 78.5752)
