from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from commoner_probe import wcd_dashboard as wd
from commoner_probe.validate import validate_corpus


class _FakeResp:
    def __init__(self, body: str, *, status_code: int = 200) -> None:
        self.status_code = status_code
        self.content = body.encode("utf-8")
        self.text = body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, routes: dict[str, str]) -> None:
        self.routes = routes

    def get(self, url: str, timeout: int = 30) -> _FakeResp:  # noqa: ARG002
        if url in self.routes:
            return _FakeResp(self.routes[url])
        raise AssertionError(f"Unexpected URL requested: {url}")


DASHBOARD_2017_HTML = """
<html><body>
  <select id="sources">
    <option value="">--Select--</option>
    <option value="all">ALL INDIA</option>
    <option value="10">BIHAR</option>
  </select>
  <table>
    <tr>
      <td>5</td><td>Bihar</td>
      <td>54,423.27</td><td>53,741.97</td><td>59,979.55</td>
      <td>38,381.93</td><td>35,851.96</td><td>24,204.64</td>
    </tr>
  </table>
</body></html>
"""

DASHBOARD_2023_HTML = """
<html><body>
  <table>
    <tr>
      <td>5</td><td>Bihar</td>
      <td>120,925.66</td><td>89,722.77</td><td>0.00</td>
      <td>74,804.33</td><td>78,384.98</td><td>0.00</td>
    </tr>
  </table>
</body></html>
"""

STATE_ALL_JSON = json.dumps(
    {
        "anganwadi_centers": "1397000",
        "operational_anganwadi": "1396979",
        "rented_building": "256025",
    }
)

STATE_BIHAR_JSON = json.dumps(
    {
        "anganwadi_centers": "115009",
        "operational_anganwadi": "114985",
        "rented_building": "60858",
        "drinking_water_facility": "98014",
        "toilet_facility": "99567",
        "snp_beneficiaries": "9119769",
        "pregnant_women": 896237,
    }
)


def test_parse_state_options_and_funds_table_bihar_2017_18():
    states = wd.parse_state_options(DASHBOARD_2017_HTML)
    assert states == {"all": "ALL INDIA", "10": "BIHAR"}

    rows = wd.parse_funds_table(DASHBOARD_2017_HTML, selected_year=2017)
    assert len(rows) == 1
    row = rows[0]
    assert row["fy"] == "2017-2018"
    assert row["snp_apip_approved_lakh"] == 54423.27
    assert row["snp_funds_released_lakh"] == 53741.97
    assert row["snp_funds_utilized_lakh"] == 59979.55
    assert row["icds_gen_apip_approved_lakh"] == 38381.93
    assert row["icds_gen_funds_released_lakh"] == 35851.96
    assert row["icds_gen_funds_utilized_lakh"] == 24204.64
    assert row["snp_utilization_zero_unreported"] is False


def test_parse_funds_table_flags_zero_recent_utilization():
    rows = wd.parse_funds_table(DASHBOARD_2023_HTML, selected_year=2023)
    assert rows[0]["snp_funds_utilized_lakh"] == 0.0
    assert rows[0]["snp_utilization_zero_unreported"] is True
    assert rows[0]["icds_gen_utilization_zero_unreported"] is True


def test_parse_funds_table_raises_when_empty():
    with pytest.raises(LookupError):
        wd.parse_funds_table("<html><body>no table</body></html>", selected_year=2017)


def test_parse_state_metrics_normalizes_integer_strings():
    parsed = wd.parse_state_metrics(
        json.loads(STATE_BIHAR_JSON),
        state_code="10",
        state_name="BIHAR",
    )
    assert parsed["metrics"]["operational_anganwadi"] == 114985
    assert parsed["metrics"]["rented_building"] == 60858
    assert parsed["metrics"]["pregnant_women"] == 896237


def test_retired_apip_urls_preserve_literal_trailing_space():
    urls = [item["original_url"] for item in wd.RETIRED_WCD_APIP_URLS]
    assert "https://wcd.nic.in/sites/default/files/APIP%20Minutes%202017-18%20.pdf" in urls
    assert len(wd.RETIRED_WCD_APIP_URLS) == 3
    for item in wd.RETIRED_WCD_APIP_URLS:
        assert item["wayback_replay_url"].startswith("https://web.archive.org/web/")


def test_run_dashboard_harvest_writes_outputs_and_sha256_manifest(tmp_path: Path):
    routes = {
        f"{wd.DASHBOARD_URL}?selected_year=2017": DASHBOARD_2017_HTML,
        f"{wd.DASHBOARD_URL}?selected_year=2023": DASHBOARD_2023_HTML,
        f"{wd.STATE_DATA_URL}?state_code=all": STATE_ALL_JSON,
        f"{wd.STATE_DATA_URL}?state_code=10": STATE_BIHAR_JSON,
    }
    res = wd.run_dashboard_harvest(
        tmp_path,
        years=(2017, 2023),
        rate_limit_sec=0.0,
        session=_FakeSession(routes),
    )
    assert res["funds_rows"] == 2
    assert res["state_metrics_rows"] == 2
    assert res["funds_jsonl_path"].is_file()
    assert res["funds_csv_path"].is_file()
    assert res["state_metrics_path"].is_file()
    assert res["manifest_jsonl_path"].is_file()
    assert res["manifest_path"].is_file()

    digest_map = {}
    for line in res["manifest_path"].read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        digest_map[rel] = digest
    for rel, expected in digest_map.items():
        assert hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest() == expected
    assert validate_corpus(tmp_path) is True
