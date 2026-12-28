# SPDX-License-Identifier: MIT
"""Bihar ICDS Aangan ASMX GIS endpoint and public report-table adapter.

Reuses ``commoner_probe.awc`` for supervised sector harvesting and
``commoner_probe.http_client.make_session`` for HTTP requests. Strips
``SevikaMobileNo`` PII by default.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .awc import AwcRecord, run_awc_harvest
from .http_client import make_session
from .supervisor import PolitePacer, Task

BASE_URL = "https://icdsaangan.bihar.gov.in/AanganMandey"
ASMX_BASE_URL = f"{BASE_URL}/AANGANwebservice.asmx"
DEFAULT_MENU_URL = f"{BASE_URL}/Default.aspx"
DEFAULT_MENU_BASE_URL = f"{BASE_URL}/AANGAN/Default.aspx"

BIHAR_LAT_BOUNDS: tuple[float, float] = (24.0, 28.0)
BIHAR_LON_BOUNDS: tuple[float, float] = (83.0, 89.0)
PII_XML_FIELDS: frozenset[str] = frozenset({"SevikaMobileNo"})
SKIP_MENU_PATTERNS: tuple[str, ...] = (
    "login",
    "entrydeathanudaan",
    "contactus",
    "applicationpolicy",
    "default.aspx",
)

STATIC_ASSETS: dict[str, str] = {
    "PdfFile_476.pdf": f"{BASE_URL}/AANGAN/PdfFile/476.pdf",
    "1_StateBoundary.geojson": f"{BASE_URL}/AANGAN/MapData/AdministrativeBounadries/1_StateBoundary.geojson",
    "2_DistrictBoundary.geojson": f"{BASE_URL}/AANGAN/MapData/AdministrativeBounadries/2_DistrictBoundary.geojson",
    "3_BlockBoundary.geojson": f"{BASE_URL}/AANGAN/MapData/AdministrativeBounadries/3_BlockBoundary.geojson",
    "AanganApp27_2018-09-01.apk": f"{BASE_URL}/eAccount/APK/AanganApp27.apk",
}

PUBLIC_REPORT_PAGES: dict[str, str] = {
    "AWCSurveyStatusReport.aspx": f"{BASE_URL}/eAccount/AWCSurveyStatusReport.aspx",
    "DstWiseTotAWC.aspx": f"{BASE_URL}/eAccount/DstWiseTotAWC.aspx",
    "BuildingStatus.aspx": f"{BASE_URL}/eAccount/BuildingStatus.aspx",
    "DstWiseVoucherDetails.aspx": f"{BASE_URL}/eAccount/DstWiseVoucherDetails.aspx",
    "TabReport.aspx": f"{BASE_URL}/eAccount/TabReport.aspx",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _http_get_bytes(session: Any, url: str, *, timeout: int = 30) -> tuple[int, bytes, str]:
    resp = session.get(url, timeout=timeout)
    status = int(getattr(resp, "status_code", 200))
    if status >= 400:
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()
        raise RuntimeError(f"HTTP {status} for {url}")
    raw = getattr(resp, "content", None)
    if raw is None:
        raw = str(getattr(resp, "text", "")).encode("utf-8")
    elif isinstance(raw, str):
        raw = raw.encode("utf-8")
    final_url = str(getattr(resp, "url", url) or url)
    return status, raw, final_url


def _http_get_text(session: Any, url: str, *, timeout: int = 30) -> str:
    _, raw, _ = _http_get_bytes(session, url, timeout=timeout)
    return raw.decode("utf-8", "replace")


def _xml_children_map(element: ET.Element) -> dict[str, str]:
    return {child.tag.split("}")[-1]: (child.text or "").strip() for child in element}


def _parse_xml_items(xml_text: str, item_suffix: str) -> list[dict[str, str]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, str]] = []
    for elem in root.iter():
        if elem.tag.endswith(item_suffix):
            items.append(_xml_children_map(elem))
    return items


def _float_or_none(value: str) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _int_or_none(value: str) -> int | None:
    text = (value or "").replace(",", "").strip()
    if not text or not re.match(r"^-?\d+$", text):
        return None
    return int(text)


def is_valid_bihar_coord(lat: float | None, lon: float | None) -> bool:
    """Return True when ``(lat, lon)`` lies inside Bihar's bounding box."""
    if lat is None or lon is None:
        return False
    return (
        BIHAR_LAT_BOUNDS[0] <= lat <= BIHAR_LAT_BOUNDS[1]
        and BIHAR_LON_BOUNDS[0] <= lon <= BIHAR_LON_BOUNDS[1]
    )


def list_districts(session: Any, *, base_url: str = ASMX_BASE_URL) -> list[dict[str, str]]:
    """Fetch district codes and names from ``ASMX/DistrictList``."""
    xml_text = _http_get_text(session, f"{base_url}/DistrictList")
    return [
        {
            "district_code": item.get("District_Code", ""),
            "district": item.get("District", ""),
        }
        for item in _parse_xml_items(xml_text, "MobDistrict")
        if item.get("District_Code")
    ]


def list_projects(
    session: Any,
    district_code: str,
    *,
    base_url: str = ASMX_BASE_URL,
) -> list[dict[str, str]]:
    """Fetch projects for one district from ``ASMX/ProjectList?DistCode=...``."""
    query = urllib.parse.urlencode({"DistCode": district_code})
    xml_text = _http_get_text(session, f"{base_url}/ProjectList?{query}")
    return [
        {
            "project_code": item.get("Project_Code", ""),
            "project": item.get("Project_Name", ""),
            "project_hn": item.get("Project_Name_hn", ""),
            "district_code": item.get("DistCode", district_code),
        }
        for item in _parse_xml_items(xml_text, "MobProject")
        if item.get("Project_Code")
    ]


def list_sectors(
    session: Any,
    district_code: str,
    project_code: str,
    *,
    base_url: str = ASMX_BASE_URL,
) -> list[dict[str, str]]:
    """Fetch sectors for one project from ``ASMX/SectorList?DistCode=...&ProjectCode=...``."""
    query = urllib.parse.urlencode({"DistCode": district_code, "ProjectCode": project_code})
    xml_text = _http_get_text(session, f"{base_url}/SectorList?{query}")
    return [
        {
            "sector_code": item.get("SectorCode", ""),
            "sector": item.get("SectorName", ""),
            "sector_hn": item.get("SectorName_Hn", ""),
            "project_code": item.get("Project_Code", project_code),
            "district_code": item.get("DistCode", district_code),
        }
        for item in _parse_xml_items(xml_text, "MobSector")
        if item.get("SectorCode")
    ]


def parse_gis_xml(
    xml_text: str,
    *,
    district_code: str = "",
    project_code: str = "",
    sector_code: str = "",
    source_url: str = "",
    include_pii: bool = False,
) -> list[AwcRecord]:
    """Parse ``MapAanganbadi`` XML items into canonical ``AwcRecord`` objects."""
    records: list[AwcRecord] = []
    for item in _parse_xml_items(xml_text, "MapAanganbadi"):
        awc_code = item.get("AWC_Code", "")
        awc_name = item.get("AWCName", "")
        if not awc_code and not awc_name:
            continue
        lat = _float_or_none(item.get("Latitude", ""))
        lon = _float_or_none(item.get("Longitude", ""))
        extras: dict[str, Any] = {
            "awc_type": item.get("AWCType", ""),
            "active": item.get("Active", ""),
            "water_facility": item.get("WaterFaceAvl", ""),
            "building_img": item.get("Building_Img", ""),
            "sevika_pic": item.get("SevikaPic", ""),
            "sahayika_pic": item.get("SahayikaPic", ""),
            "valid_bihar_coord": is_valid_bihar_coord(lat, lon),
        }
        if include_pii:
            extras["sevika_mobile"] = item.get("SevikaMobileNo", "")
        rec_id = f"{sector_code}|{awc_code}" if (sector_code and awc_code) else (awc_code or awc_name)
        records.append(
            AwcRecord(
                state="BR",
                record_id=rec_id,
                awc_code=awc_code,
                awc_name=awc_name,
                district=item.get("DistrictName", ""),
                district_code=district_code,
                project=item.get("ProjectName", ""),
                project_code=project_code,
                sector=item.get("SectorName", ""),
                sector_code=sector_code,
                lat=lat,
                lon=lon,
                source_url=source_url or f"{ASMX_BASE_URL}/ViewAanganwadiOnGISMap",
                extras=extras,
            )
        )
    return records


def fetch_sector_gis(
    session: Any,
    district_code: str,
    project_code: str,
    sector_code: str,
    *,
    base_url: str = ASMX_BASE_URL,
    include_pii: bool = False,
) -> list[AwcRecord]:
    """Fetch GIS records for one sector from ``ViewAanganwadiOnGISMap``."""
    query = urllib.parse.urlencode(
        {
            "DistrictCode": district_code,
            "ProjectCode": project_code,
            "SectorCode": sector_code,
        }
    )
    url = f"{base_url}/ViewAanganwadiOnGISMap?{query}"
    xml_text = _http_get_text(session, url)
    return parse_gis_xml(
        xml_text,
        district_code=district_code,
        project_code=project_code,
        sector_code=sector_code,
        source_url=url,
        include_pii=include_pii,
    )


class BiharAanganGisAdapter:
    """``AwcAdapter`` for Bihar ICDS ``AANGANwebservice.asmx`` GIS records."""

    state = "BR"
    source_url = ASMX_BASE_URL

    def __init__(
        self,
        *,
        base_url: str = ASMX_BASE_URL,
        include_pii: bool = False,
    ) -> None:
        self.base_url = base_url
        self.include_pii = include_pii

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:
        tasks: list[Task] = []
        needle = only_district.strip().lower() if only_district else None
        for dist in list_districts(session, base_url=self.base_url):
            d_code = dist["district_code"]
            d_name = dist["district"]
            if needle and needle not in (d_code.lower(), d_name.lower()):
                continue
            for proj in list_projects(session, d_code, base_url=self.base_url):
                p_code = proj["project_code"]
                for sec in list_sectors(session, d_code, p_code, base_url=self.base_url):
                    s_code = sec["sector_code"]
                    tasks.append(
                        Task(
                            key=f"{d_code}|{p_code}|{s_code}",
                            payload={
                                "district_code": d_code,
                                "district": d_name,
                                "project_code": p_code,
                                "project": proj["project"],
                                "sector_code": s_code,
                                "sector": sec["sector"],
                            },
                        )
                    )
        return tasks

    def fetch_task(
        self,
        session: Any,
        task: Task,
        *,
        pacer: PolitePacer | None = None,
    ) -> list[AwcRecord]:
        if pacer is not None:
            pacer.wait()
        p = task.payload
        return fetch_sector_gis(
            session,
            str(p["district_code"]),
            str(p["project_code"]),
            str(p["sector_code"]),
            base_url=self.base_url,
            include_pii=self.include_pii,
        )


def _write_gis_manifest_jsonl(out_dir: Path, *, subdir: str = "sectors") -> Path:
    rows: list[str] = []
    sectors_dir = out_dir / subdir
    if sectors_dir.is_dir():
        for gz_path in sorted(sectors_dir.rglob("*.jsonl.gz")):
            line_count = 0
            with gzip.open(gz_path, "rt", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        line_count += 1
            entry = {
                "kind": "bihar_aangan_gis_sector",
                "file": gz_path.relative_to(out_dir).as_posix(),
                "bytes": gz_path.stat().st_size,
                "sha256": _sha256_file(gz_path),
                "rows": line_count,
                "source_url": f"{ASMX_BASE_URL}/ViewAanganwadiOnGISMap",
                "fetched_at": _now_iso(),
            }
            rows.append(json.dumps(entry, ensure_ascii=False))
    manifest_jsonl = out_dir / "manifest.jsonl"
    _atomic_write_text(manifest_jsonl, ("\n".join(rows) + "\n") if rows else "")
    return manifest_jsonl


def run_gis_harvest(
    out_dir: Path,
    *,
    only_district: str | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.25,
    verify_tls: bool = True,
    include_pii: bool = False,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised Bihar Aangan GIS harvest with atomic output and manifests."""
    out_dir = Path(out_dir)
    result = run_awc_harvest(
        BiharAanganGisAdapter(include_pii=include_pii),
        out_dir,
        only_district=only_district,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        session_factory=session_factory,
        log=log,
    )
    result["manifest_jsonl_path"] = _write_gis_manifest_jsonl(out_dir)
    return result


class _GridViewExtractor(HTMLParser):
    """Depth-aware HTML table extractor that ignores nested child table cells."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "table":
            node: dict[str, Any] = {
                "id": ad.get("id", ""),
                "headers": [],
                "rows": [],
                "cur_tr": None,
                "cur_tr_is_header": False,
                "cur_cell": None,
            }
            self._stack.append(node)
            self.tables.append(node)
        elif tag == "tr" and self._stack:
            top = self._stack[-1]
            top["cur_tr"] = []
            top["cur_tr_is_header"] = False
        elif tag in ("th", "td") and self._stack:
            top = self._stack[-1]
            if top["cur_tr"] is not None:
                top["cur_cell"] = []
                if tag == "th":
                    top["cur_tr_is_header"] = True

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1]["cur_cell"] is not None:
            self._stack[-1]["cur_cell"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("th", "td") and self._stack:
            top = self._stack[-1]
            if top["cur_cell"] is not None and top["cur_tr"] is not None:
                text = " ".join("".join(top["cur_cell"]).replace("\xa0", " ").split())
                top["cur_tr"].append(text)
                top["cur_cell"] = None
        elif tag == "tr" and self._stack:
            top = self._stack[-1]
            if top["cur_tr"] is not None:
                row = top["cur_tr"]
                if top["cur_tr_is_header"] and not top["headers"] and any(row):
                    top["headers"] = row
                elif any(row):
                    top["rows"].append(row)
                top["cur_tr"] = None
        elif tag == "table" and self._stack:
            self._stack.pop()


def extract_main_gridview(html_text: str) -> tuple[list[str], list[list[str]], str]:
    """Return ``(headers, rows, table_id)`` for the primary GridView on a page."""
    parser = _GridViewExtractor()
    parser.feed(html_text)
    candidates = [t for t in parser.tables if t["rows"]]
    if not candidates:
        return [], [], ""

    def _score(tbl: dict[str, Any]) -> tuple[int, int, int]:
        nrows = len(tbl["rows"])
        is_main = 1 if (tbl["id"].startswith("ctl00_MainContent_") and nrows >= 2) else 0
        return (is_main, nrows, len(tbl["headers"]))

    best = max(candidates, key=_score)
    max_raw = max(candidates, key=lambda t: len(t["rows"]))
    if len(best["rows"]) < 2 and len(max_raw["rows"]) > len(best["rows"]):
        best = max_raw
    return best["headers"], best["rows"], best["id"]


def _is_total_row(row: Sequence[str]) -> bool:
    return any("total" in cell.lower() for cell in row[:3])


_NON_MEASURE_HEADERS = ("sl. no", "sl no", "district", "project", "sector", "total awc", "active awc", "inactive awc", "contact", "mobile", "phone")


def _measure_indices(headers: Sequence[str] | None, width: int) -> list[int]:
    if not headers:
        return list(range(2, width))
    indices = [
        idx
        for idx, hdr in enumerate(headers)
        if not any(tok in hdr.lower() for tok in _NON_MEASURE_HEADERS)
    ]
    return indices or list(range(2, width))


def _row_measure_numbers(row: Sequence[str], indices: Sequence[int]) -> list[float]:
    nums: list[float] = []
    for idx in indices:
        if idx >= len(row):
            continue
        cleaned = row[idx].replace(",", "").strip()
        if re.match(r"^-?\d+(?:\.\d+)?$", cleaned):
            nums.append(float(cleaned))
    return nums


def zero_row_fraction(rows: Sequence[Sequence[str]], headers: Sequence[str] | None = None) -> float:
    """Return the fraction of non-total rows whose numeric measure cells are all zero."""
    data_rows = [row for row in rows if not _is_total_row(row)]
    if not data_rows:
        return 0.0
    width = max(len(row) for row in data_rows)
    indices = _measure_indices(headers, width)
    measured = 0
    all_zero = 0
    for row in data_rows:
        nums = _row_measure_numbers(row, indices)
        if not nums:
            continue
        measured += 1
        if all(val == 0 for val in nums):
            all_zero += 1
    return (all_zero / measured) if measured else 0.0


def is_hollow_table(rows: Sequence[Sequence[str]], headers: Sequence[str] | None = None) -> bool:
    """Return True when every numeric measure cell in non-total rows equals zero."""
    data_rows = [row for row in rows if not _is_total_row(row)]
    if not data_rows:
        return False
    width = max(len(row) for row in data_rows)
    indices = _measure_indices(headers, width)
    nums: list[float] = []
    for row in data_rows:
        nums.extend(_row_measure_numbers(row, indices))
    return bool(nums) and all(val == 0 for val in nums)


def detect_duplicate_rows(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    """Return duplicate district keys or ``DISTRICT|PROJECT`` keys."""
    hdr_lower = [h.lower() for h in headers]
    dist_idx = next((i for i, h in enumerate(hdr_lower) if "district" in h), 1)
    proj_idx = next((i for i, h in enumerate(hdr_lower) if "project" in h), None)

    seen_keys: list[str] = []
    for row in rows:
        if _is_total_row(row) or len(row) <= dist_idx:
            continue
        if not re.match(r"^\d+\.?$", row[0].strip()):
            continue
        dist_val = row[dist_idx].strip().upper()
        if not dist_val:
            continue
        if proj_idx is not None and len(row) > proj_idx:
            proj_val = row[proj_idx].strip().upper()
            seen_keys.append(f"{dist_val}|{proj_val}")
        else:
            seen_keys.append(dist_val)
    return sorted({key for key in seen_keys if seen_keys.count(key) > 1})


def _strip_pii_columns(
    headers: list[str],
    rows: list[list[str]],
    *,
    include_pii: bool,
) -> tuple[list[str], list[list[str]]]:
    if include_pii or not headers:
        return headers, rows
    drop = {
        idx
        for idx, hdr in enumerate(headers)
        if any(tok in hdr.lower() for tok in ("sevikamobile", "sevika mobile"))
    }
    if not drop:
        return headers, rows
    clean_headers = [h for i, h in enumerate(headers) if i not in drop]
    clean_rows = [[c for i, c in enumerate(row) if i not in drop] for row in rows]
    return clean_headers, clean_rows


def _column_index(headers: Sequence[str], *fragments: str, exclude: Sequence[str] = ()) -> int | None:
    for idx, hdr in enumerate(headers):
        low = hdr.lower()
        if any(ex in low for ex in exclude):
            continue
        if any(frag in low for frag in fragments):
            return idx
    return None


def parse_survey_status_report(html_text: str) -> dict[str, Any]:
    """Parse ``AWCSurveyStatusReport.aspx`` and check total reconciliation."""
    headers, rows, table_id = extract_main_gridview(html_text)
    if not rows or not headers:
        raise LookupError("AWCSurveyStatusReport table not found on page")

    i_dist = _column_index(headers, "district")
    i_total = _column_index(headers, "total awc", "total")
    i_completed = _column_index(headers, "completed", exclude=("incomplet", "not complet"))
    i_govt = _column_index(headers, "government", "govt")
    i_rented = _column_index(headers, "rented")
    i_incomplete = _column_index(headers, "incomplet", "not complet", "pending")
    if None in (i_dist, i_total, i_completed, i_govt, i_rented):
        raise LookupError(f"AWCSurveyStatusReport unexpected headers: {headers!r}")

    districts: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    total_row_dict: dict[str, Any] | None = None

    for row in rows:
        if len(row) <= max(i_dist, i_total, i_completed, i_govt, i_rented):
            continue
        is_tot = _is_total_row(row)
        total_val = _int_or_none(row[i_total])
        completed_val = _int_or_none(row[i_completed])
        govt_val = _int_or_none(row[i_govt])
        rented_val = _int_or_none(row[i_rented])
        printed_incomp = (
            _int_or_none(row[i_incomplete]) if (i_incomplete is not None and len(row) > i_incomplete) else None
        )
        sum_govt_rented = (
            govt_val + rented_val if (govt_val is not None and rented_val is not None) else None
        )
        computed_incomp = (
            total_val - completed_val if (total_val is not None and completed_val is not None) else None
        )
        entry = {
            "district": row[i_dist].strip(),
            "total_awc": total_val,
            "completed_awc": completed_val,
            "government_awc": govt_val,
            "rented_awc": rented_val,
            "incompleted_printed": printed_incomp,
            "incompleted_computed": computed_incomp,
            "govt_plus_rented_matches_completed": (
                sum_govt_rented == completed_val
                if (sum_govt_rented is not None and completed_val is not None)
                else None
            ),
        }
        if is_tot:
            total_row_dict = entry
        else:
            districts.append(entry)
            if (
                entry["govt_plus_rented_matches_completed"] is False
                or (computed_incomp is not None and computed_incomp < 0)
            ):
                mismatches.append(entry)

    if total_row_dict is None and districts:
        tot_awc = sum(d["total_awc"] or 0 for d in districts)
        tot_comp = sum(d["completed_awc"] or 0 for d in districts)
        tot_govt = sum(d["government_awc"] or 0 for d in districts)
        tot_rent = sum(d["rented_awc"] or 0 for d in districts)
        total_row_dict = {
            "district": "TOTAL",
            "total_awc": tot_awc,
            "completed_awc": tot_comp,
            "government_awc": tot_govt,
            "rented_awc": tot_rent,
            "incompleted_printed": None,
            "incompleted_computed": tot_awc - tot_comp,
            "govt_plus_rented_matches_completed": (tot_govt + tot_rent == tot_comp),
        }

    incomp_disc = total_row_dict["incompleted_computed"] if total_row_dict else None
    return {
        "table_id": table_id,
        "headers": headers,
        "districts": districts,
        "totals": total_row_dict,
        "incompleted_discrepancy": incomp_disc,
        "has_negative_incomplete": bool(incomp_disc is not None and incomp_disc < 0),
        "mismatches": mismatches,
        "duplicate_keys": detect_duplicate_rows(headers, rows),
    }


def _strip_tags(raw: str) -> str:
    return re.sub(r"<[^>]+>|\s+", " ", raw).replace("&nbsp;", " ").strip()


def discover_public_pages(
    default_html: str,
    *,
    base_url: str = DEFAULT_MENU_BASE_URL,
) -> dict[str, str]:
    """Return ``{url: label}`` for public ``.aspx`` pages linked from ``Default.aspx``."""
    discovered: dict[str, str] = {}
    for attrs, text in re.findall(r"<a([^>]*)>(.*?)</a>", default_html, re.S | re.I):
        hrefs = re.findall(r'href=["\']([^"\']+)["\']', attrs, re.I)
        if not hrefs:
            continue
        href = hrefs[0].strip()
        if not href.lower().endswith(".aspx"):
            continue
        full = urllib.parse.urljoin(base_url, href)
        if "icdsaangan.bihar.gov.in" not in full.lower():
            continue
        if any(pat in full.lower() for pat in SKIP_MENU_PATTERNS):
            continue
        discovered.setdefault(full, _strip_tags(text))
    return discovered


def parse_public_report_page(
    html_text: str,
    *,
    url: str = "",
    final_url: str = "",
    include_pii: bool = False,
) -> dict[str, Any]:
    """Parse one public ``AanganMandey`` report page and classify its table."""
    selects = []
    for sid, body in re.findall(
        r'<select[^>]*id=["\']([^"\']+)["\'][^>]*>(.*?)</select>', html_text, re.S | re.I
    ):
        selects.append({"id": sid, "options": len(re.findall(r"<option", body, re.I))})
    raw_headers, raw_rows, table_id = extract_main_gridview(html_text)
    headers, rows = _strip_pii_columns(raw_headers, raw_rows, include_pii=include_pii)
    pii_stripped = (not include_pii) and (
        len(headers) != len(raw_headers) or "sevikamobileno" in html_text.lower()
    )
    has_table = bool(rows and table_id.startswith("ctl00_MainContent_"))
    login_redirect = "login" in (final_url or url).lower()
    dup_keys = detect_duplicate_rows(headers, rows) if has_table else []
    hollow = is_hollow_table(rows, headers) if has_table else False
    zero_share = zero_row_fraction(rows, headers) if has_table else 0.0
    postbacks = len(re.findall(r"__doPostBack\(", html_text))

    if login_redirect:
        verdict = "login-walled"
    elif not has_table and selects:
        verdict = "form-query"
    elif not has_table:
        verdict = "empty"
    elif hollow:
        verdict = "hollow-zeros"
    elif zero_share >= 0.95:
        verdict = "nearly-hollow"
    else:
        verdict = "populated"

    return {
        "url": url,
        "final_url": final_url or url,
        "table_id": table_id,
        "headers": headers,
        "rows": rows if has_table else [],
        "row_count": len(rows) if has_table else 0,
        "duplicate_keys": dup_keys,
        "hollow": hollow,
        "zero_row_fraction": round(zero_share, 4),
        "select_count": len(selects),
        "selects": selects,
        "postbacks": postbacks,
        "pii_stripped": pii_stripped,
        "verdict": verdict,
    }


def _slug_from_url(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    part = path.split("/AanganMandey/", 1)[-1].replace("/", "__")
    return re.sub(r"[^A-Za-z0-9._-]+", "_", part)


def _write_sha256_tree_manifest(out_dir: Path) -> Path:
    lines: list[str] = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.txt":
            lines.append(f"{_sha256_file(path)}  {path.relative_to(out_dir).as_posix()}")
    manifest_path = out_dir / "MANIFEST.txt"
    _atomic_write_text(manifest_path, ("\n".join(lines) + "\n") if lines else "")
    return manifest_path


def crawl_public_reports(
    out_dir: Path,
    *,
    session: Any | None = None,
    user_agent: str | None = None,
    verify_tls: bool = True,
    include_assets: bool = False,
    include_pii: bool = False,
    rate_limit_sec: float = 0.25,
) -> dict[str, Any]:
    """Discover and archive public ``AanganMandey`` report tables atomically."""
    out_dir = Path(out_dir)
    html_dir = out_dir / "html"
    tables_dir = out_dir / "tables"
    assets_dir = out_dir / "assets"
    for directory in (html_dir, tables_dir):
        directory.mkdir(parents=True, exist_ok=True)
    if include_assets:
        assets_dir.mkdir(parents=True, exist_ok=True)

    active_session = (
        session
        if session is not None
        else make_session(rate_limit_sec=0.0, user_agent=user_agent, verify=verify_tls)
    )
    _, menu_raw, menu_final = _http_get_bytes(active_session, DEFAULT_MENU_URL)
    _atomic_write_bytes(html_dir / "Default.aspx.html", menu_raw)
    discovered = discover_public_pages(menu_raw.decode("utf-8", "replace"), base_url=menu_final)

    manifest_rows: list[dict[str, Any]] = []
    pages_summary: list[dict[str, Any]] = []

    for url, label in sorted(discovered.items()):
        slug = _slug_from_url(url)
        try:
            if rate_limit_sec > 0:
                time.sleep(rate_limit_sec)
            status, raw, final_url = _http_get_bytes(active_session, url, timeout=30)
            html_path = html_dir / f"{slug}.html"
            parsed = parse_public_report_page(
                raw.decode("utf-8", "replace"),
                url=url,
                final_url=final_url,
                include_pii=include_pii,
            )
            if include_pii or not parsed["pii_stripped"]:
                _atomic_write_bytes(html_path, raw)
                html_rel = html_path.relative_to(out_dir).as_posix()
            else:
                if html_path.exists():
                    html_path.unlink()
                html_rel = ""
            csv_rel = ""
            if parsed["rows"]:
                csv_path = tables_dir / f"{slug}.csv"
                buf = io.StringIO()
                writer = csv.writer(buf)
                if parsed["headers"]:
                    writer.writerow(parsed["headers"])
                writer.writerows(parsed["rows"])
                _atomic_write_text(csv_path, buf.getvalue())
                csv_rel = csv_path.relative_to(out_dir).as_posix()

            rec = {
                "kind": "bihar_aangan_report_page",
                "label": label,
                "url": url,
                "final_url": final_url,
                "slug": slug,
                "status": status,
                "bytes": len(raw),
                "sha256": _sha256_bytes(raw),
                "html_file": html_rel,
                "csv_file": csv_rel,
                "table_id": parsed["table_id"],
                "row_count": parsed["row_count"],
                "duplicate_keys": parsed["duplicate_keys"],
                "hollow": parsed["hollow"],
                "verdict": parsed["verdict"],
                "fetched_at": _now_iso(),
            }
        except Exception as exc:  # noqa: BLE001
            rec = {
                "kind": "bihar_aangan_report_page",
                "label": label,
                "url": url,
                "slug": slug,
                "verdict": "error",
                "error": repr(exc),
                "fetched_at": _now_iso(),
            }
        manifest_rows.append(rec)
        pages_summary.append(rec)

    assets_summary: list[dict[str, Any]] = []
    if include_assets:
        for fname, asset_url in STATIC_ASSETS.items():
            try:
                status, raw, _ = _http_get_bytes(active_session, asset_url, timeout=60)
                dest = assets_dir / fname
                _atomic_write_bytes(dest, raw)
                entry = {
                    "kind": "bihar_aangan_static_asset",
                    "file": dest.relative_to(out_dir).as_posix(),
                    "url": asset_url,
                    "status": status,
                    "bytes": len(raw),
                    "sha256": _sha256_bytes(raw),
                    "fetched_at": _now_iso(),
                }
            except Exception as exc:  # noqa: BLE001
                entry = {
                    "kind": "bihar_aangan_static_asset",
                    "file": fname,
                    "url": asset_url,
                    "verdict": "error",
                    "error": repr(exc),
                    "fetched_at": _now_iso(),
                }
            manifest_rows.append(entry)
            assets_summary.append(entry)

    manifest_jsonl = out_dir / "manifest.jsonl"
    _atomic_write_text(
        manifest_jsonl,
        "\n".join(json.dumps(row, ensure_ascii=False) for row in manifest_rows) + ("\n" if manifest_rows else ""),
    )
    manifest_txt = _write_sha256_tree_manifest(out_dir)
    return {
        "pages": pages_summary,
        "assets": assets_summary,
        "manifest_jsonl_path": manifest_jsonl,
        "manifest_path": manifest_txt,
    }


def _visits_cmd(args: argparse.Namespace) -> int:
    from .aangan_visits import find_projects, harvest_visits  # imports this module

    session = make_session(rate_limit_sec=args.rate, verify=not args.insecure)
    projects = [p for p in find_projects(session, args.districts)
                if args.project in (None, p[1])]
    if not projects:
        raise SystemExit(f"no project {args.project} in the districts asked for")
    counts = harvest_visits(Path(args.out), projects, args.fys, session=session,
                            log=lambda line: print(line, file=sys.stderr, flush=True))
    print(json.dumps(counts))
    return 1 if counts["errors"] else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bihar ICDS Aangan GIS and public report adapter")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gis = sub.add_parser("gis", help="Harvest ViewAanganwadiOnGISMap sector XML")
    p_gis.add_argument("--out", required=True, help="Output directory")
    p_gis.add_argument("--district", default=None, help="Filter to one district name or code")
    p_gis.add_argument("--workers", type=int, default=2)
    p_gis.add_argument("--rate", type=float, default=0.25)
    p_gis.add_argument("--insecure", action="store_true", help="Disable TLS verification explicitly")
    p_gis.add_argument("--include-pii", action="store_true", help="Retain SevikaMobileNo field")

    p_rep = sub.add_parser("reports", help="Discover and archive public AanganMandey report tables")
    p_rep.add_argument("--out", required=True, help="Output directory")
    p_rep.add_argument("--rate", type=float, default=0.25)
    p_rep.add_argument("--include-assets", action="store_true")
    p_rep.add_argument("--insecure", action="store_true", help="Disable TLS verification explicitly")
    p_rep.add_argument("--user-agent", default=None, help="Explicit User-Agent header override")
    p_rep.add_argument("--include-pii", action="store_true")

    p_vis = sub.add_parser(
        "visits", help="Harvest the visit register (ProgressReport3), one file per project and year",
        epilog="example: visits --out data/visits --fys 2425 2526 --districts 209")
    p_vis.add_argument("--out", required=True, help="Output directory")
    p_vis.add_argument("--fys", nargs="+", required=True, metavar="YYZZ",
                       help="Financial years, e.g. 2526 for 2025-26")
    scope = p_vis.add_mutually_exclusive_group(required=True)
    scope.add_argument("--districts", nargs="+", metavar="CODE", help="District codes")
    scope.add_argument("--all-districts", action="store_true",
                       help="Every district. One year is about 540 reports")
    p_vis.add_argument("--project", default=None, help="Only this project code")
    p_vis.add_argument("--rate", type=float, default=1.0, help="Seconds between requests")
    p_vis.add_argument("--insecure", action="store_true", help="Disable TLS verification explicitly")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "visits":
        return _visits_cmd(args)
    if args.cmd == "gis":
        res = run_gis_harvest(
            Path(args.out),
            only_district=args.district,
            workers=args.workers,
            rate_limit_sec=args.rate,
            verify_tls=not args.insecure,
            include_pii=args.include_pii,
        )
        print(json.dumps({"summary": res["summary"], "validation": res["validation"]}))
        return 0
    res = crawl_public_reports(
        Path(args.out),
        user_agent=args.user_agent,
        verify_tls=not args.insecure,
        include_assets=args.include_assets,
        include_pii=args.include_pii,
        rate_limit_sec=args.rate,
    )
    print(json.dumps({"pages": len(res["pages"]), "assets": len(res["assets"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
