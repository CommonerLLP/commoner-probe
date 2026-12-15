# SPDX-License-Identifier: MIT
"""Madhya Pradesh WCD MIS (``mpwcdmis.gov.in``) driven adapter for ``AwcAdapter``.

Reuses shared WebForms primitives from ``commoner_probe.aspnet`` and delegates all
task scheduling, retries, atomic output, and manifest generation to ``commoner_probe.awc``.
"""

from __future__ import annotations

import html as _html
import re
from pathlib import Path
from typing import Any, Callable

from .aspnet import all_inputs, asmx_call, client_state
from .awc import AwcRecord, run_awc_harvest
from .supervisor import PolitePacer, Task

BASE_URL = "https://mpwcdmis.gov.in"
ASMX_URL = f"{BASE_URL}/WebSevices/GetSelectedData.asmx"
DIRECTORY_URL = f"{BASE_URL}/awcCodeDownload.aspx"
SEARCH_URL = f"{BASE_URL}/SearchAwc.aspx"
MAP_URL = f"{BASE_URL}/ProfileAwcViewOnMap.aspx?iframe=true&width=100%&height=100%"

DIRECTORY_HEADERS = (
    "Sl.No.",
    "परियोजना",
    "परियोजना कोड",
    "सेक्टर",
    "सेक्टर कोड",
    "ग्राम",
    "ग्राम कोड",
    "आंगनवाडी",
    "कार्यकर्ता",
    "सहायिका",
    "आंगनवाडी कोड",
)

_EMPTY_WORKER_TOKENS = frozenset({"", "-", "--", "NA", "N/A", "0", "NONE", "NULL"})


def _clean_cell(raw_html: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>|\s+", " ", raw_html)).strip()


def list_divisions(session: Any) -> list[dict[str, Any]]:
    return asmx_call(session, ASMX_URL, "GetDivision", {"knownCategoryValues": "", "category": "Division"})


def list_districts(session: Any, division_id: str) -> list[dict[str, Any]]:
    return asmx_call(
        session,
        ASMX_URL,
        "GetDistrict",
        {"knownCategoryValues": f"Division:{division_id};", "category": "District"},
    )


def list_projects(session: Any, division_id: str, district_id: str) -> list[dict[str, Any]]:
    return asmx_call(
        session,
        ASMX_URL,
        "GetProject",
        {
            "knownCategoryValues": f"Division:{division_id};District:{district_id};",
            "category": "Project",
        },
    )


def list_sectors(
    session: Any, division_id: str, district_id: str, project_id: str
) -> list[dict[str, Any]]:
    return asmx_call(
        session,
        ASMX_URL,
        "GetSector",
        {
            "knownCategoryValues": (
                f"Division:{division_id};District:{district_id};Project:{project_id};"
            ),
            "category": "Sector",
        },
    )


def _match_directory_header(cells: list[str]) -> bool:
    if len(cells) < len(DIRECTORY_HEADERS):
        return False
    return all(expected in cells[idx] for idx, expected in enumerate(DIRECTORY_HEADERS))


def parse_directory_table(
    html_text: str,
    *,
    district: str = "",
    district_code: str = "",
    include_pii: bool = False,
) -> list[AwcRecord]:
    """Parse ``awcCodeDownload.aspx`` rows into canonical ``AwcRecord`` objects."""
    for tbl in re.findall(r"<table[^>]*>(.*?)</table>", html_text, re.I | re.S):
        trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tbl, re.I | re.S)
        rows = [
            [_clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.I | re.S)]
            for tr in trs
        ]
        if not rows or not _match_directory_header(rows[0]):
            continue
        records: list[AwcRecord] = []
        for cells in rows[1:]:
            if len(cells) < 11 or not cells[0].isdigit():
                continue
            awc_code = cells[10].strip()
            aww_raw = cells[8].strip()
            sah_raw = cells[9].strip()
            extras: dict[str, Any] = {
                "village": cells[5],
                "village_code": cells[6],
                "aww_filled": aww_raw.upper() not in _EMPTY_WORKER_TOKENS,
                "sahayika_filled": sah_raw.upper() not in _EMPTY_WORKER_TOKENS,
            }
            if include_pii:
                extras["aww_name"] = aww_raw
                extras["sahayika_name"] = sah_raw
            records.append(
                AwcRecord(
                    state="MP",
                    record_id=awc_code,
                    awc_code=awc_code,
                    awc_name=cells[7],
                    district=district,
                    district_code=district_code,
                    project=cells[1],
                    project_code=cells[2],
                    sector=cells[3],
                    sector_code=cells[4],
                    source_url=DIRECTORY_URL,
                    extras=extras,
                )
            )
        return records
    raise LookupError("mp_wcdmis: expected directory header table not found")


def fetch_project_directory(
    session: Any,
    division: dict[str, Any],
    district: dict[str, Any],
    project: dict[str, Any],
    *,
    include_pii: bool = False,
) -> list[AwcRecord]:
    """Fetch all directory ``AwcRecord`` items for one MP project."""
    get_resp = session.get(DIRECTORY_URL, timeout=20)
    if hasattr(get_resp, "raise_for_status"):
        get_resp.raise_for_status()
    fields = all_inputs(get_resp.text)
    fields.update(
        {
            "ddlDivision": str(division["value"]),
            "CasDivision_ClientState": client_state(str(division["value"]), division["name"]),
            "ddlDistrict": str(district["value"]),
            "CasDistrict_ClientState": client_state(str(district["value"]), district["name"]),
            "ddlProject": str(project["value"]),
            "CasProject_ClientState": client_state(str(project["value"]), project["name"]),
            "btnSearch": "Search",
        }
    )
    post_resp = session.post(DIRECTORY_URL, data=fields, timeout=30)
    if hasattr(post_resp, "raise_for_status"):
        post_resp.raise_for_status()
    return parse_directory_table(
        post_resp.text,
        district=district["name"],
        district_code=str(district["value"]),
        include_pii=include_pii,
    )


def parse_search_results(html_text: str) -> list[dict[str, str]]:
    """Extract selectable ``gvList`` view buttons from ``SearchAwc.aspx``."""
    out: list[dict[str, str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        btn_m = re.search(r'name=["\']([^"\']*gvList[^"\']*imgbtnview)["\']', tr, re.I)
        if not btn_m:
            continue
        tds = [_clean_cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.I | re.S)]
        out.append(
            {
                "button_name": btn_m.group(1),
                "division": tds[1] if len(tds) > 1 else "",
                "district": tds[2] if len(tds) > 2 else "",
                "project": tds[3] if len(tds) > 3 else "",
                "sector": tds[4] if len(tds) > 4 else "",
                "awc_name": tds[5] if len(tds) > 5 else "",
            }
        )
    return out


def _to_int(val: str) -> int:
    m = re.search(r"\d+", val or "")
    return int(m.group(0)) if m else 0


def parse_profile_html(html_text: str) -> dict[str, Any]:
    """Extract zero-PII worker tenure, nutrition, and infrastructure fields."""
    row_cells: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        cells = [_clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.I | re.S)]
        if any(cells):
            row_cells.append(cells)

    section = ""
    seen_sections = 0
    data: dict[str, Any] = {
        "aww_dob": "",
        "aww_appt_date": "",
        "aww_education": "",
        "aww_training": "",
        "sahayika_dob": "",
        "sahayika_appt_date": "",
        "sahayika_education": "",
        "sahayika_training": "",
        "beneficiaries_enrolled": {},
        "beneficiaries_actual": {},
        "beneficiaries_enrolled_total": 0,
        "beneficiaries_actual_total": 0,
        "weighed_children": 0,
        "normal_green": 0,
        "underweight_yellow": 0,
        "sam_orange": 0,
        "building": "",
        "toilet": "",
        "child_friendly_toilet": "",
        "drinking_water": "",
        "health_centre_present": False,
    }

    for cells in row_cells:
        joined = " | ".join(cells)
        if "कार्यकर्ता की जानकारी" in joined:
            section = "aww"
            seen_sections += 1
            continue
        if "सहायिका की जानकारी" in joined:
            section = "sahayika"
            seen_sections += 1
            continue
        if "पोषाहार लाभार्थी" in joined:
            section = "ben"
            seen_sections += 1
            continue
        if "पोषण स्थिति" in joined:
            section = "nut"
            seen_sections += 1
            continue
        if "मूलभूत जानकारी" in joined:
            section = "infra"
            seen_sections += 1
            continue
        if "स्वास्थ्य सेवांये" in joined or "स्वास्थ्य सेवाएं" in joined:
            section = "health"
            seen_sections += 1
            continue

        if section in ("aww", "sahayika"):
            for cell in cells:
                if ":" not in cell:
                    continue
                k, v = [part.strip() for part in cell.split(":", 1)]
                if "जन्म दिनांक" in k:
                    data[f"{section}_dob"] = v
                elif "नियुक्ति दिनांक" in k:
                    data[f"{section}_appt_date"] = v
                elif "शैक्षणिक योग्यता" in k:
                    data[f"{section}_education"] = v
                elif "प्रशिक्षण" in k:
                    data[f"{section}_training"] = v
        elif section == "ben" and len(cells) >= 3:
            category = cells[0].strip()
            if category and category != "श्रेणी":
                enrolled = _to_int(cells[1])
                actual = _to_int(cells[2])
                data["beneficiaries_enrolled"][category] = enrolled
                data["beneficiaries_actual"][category] = actual
                data["beneficiaries_enrolled_total"] += enrolled
                data["beneficiaries_actual_total"] += actual
        elif section == "nut" and len(cells) >= 2:
            key, val = cells[0], _to_int(cells[1])
            if "वजन लिये गये" in key:
                data["weighed_children"] = val
            elif "सामान्य" in key:
                data["normal_green"] = val
            elif "अति कम वजन" in key:
                data["sam_orange"] = val
            elif "कम वजन" in key:
                data["underweight_yellow"] = val
        elif section == "infra" and len(cells) >= 2:
            key, val = cells[0], cells[1].strip()
            if key == "भवन":
                data["building"] = val
            elif key == "शौचालय":
                data["toilet"] = val
            elif "बच्चों के अनुकूल शौचालय" in key:
                data["child_friendly_toilet"] = val
            elif "पेयजल" in key:
                data["drinking_water"] = val
        elif section == "health":
            for cell in cells:
                if "स्वास्थ्य केन्द्र" in cell and ":" in cell:
                    data["health_centre_present"] = bool(cell.split(":", 1)[1].strip())

    if seen_sections == 0:
        raise LookupError("mp_wcdmis: expected AWC profile sections not found")
    return data


def parse_map_coords(html_text: str) -> tuple[float | None, float | None]:
    """Parse ``(lat, lon)`` from ``ProfileAwcViewOnMap.aspx`` markup."""
    m_lat = re.search(r'"lat"\s*:\s*"([-+]?\d+(?:\.\d+)?)"', html_text)
    m_lng = re.search(r'"lng"\s*:\s*"([-+]?\d+(?:\.\d+)?)"', html_text)
    if m_lat and m_lng:
        return float(m_lat.group(1)), float(m_lng.group(1))
    m_pair = re.search(r"LatLng\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)", html_text)
    if m_pair:
        return float(m_pair.group(1)), float(m_pair.group(2))
    return None, None


def _search_sector_list(
    session: Any,
    division: dict[str, Any],
    district: dict[str, Any],
    project: dict[str, Any],
    sector: dict[str, Any],
) -> tuple[str, dict[str, str]]:
    base_state = {
        "ctl00$MainContent$ddlDivision": str(division["value"]),
        "ctl00$MainContent$CasSearchDivision_ClientState": client_state(
            str(division["value"]), division["name"]
        ),
        "ctl00$MainContent$ddlDistrict": str(district["value"]),
        "ctl00$MainContent$CasSearchDistrict_ClientState": client_state(
            str(district["value"]), district["name"]
        ),
        "ctl00$MainContent$ddlProject": str(project["value"]),
        "ctl00$MainContent$CasSearchProject_ClientState": client_state(
            str(project["value"]), project["name"]
        ),
        "ctl00$MainContent$ddlSector": str(sector["value"]),
        "ctl00$MainContent$CasSearchSector_ClientState": client_state(
            str(sector["value"]), sector["name"]
        ),
        "ctl00$MainContent$ddlAanganwadiType": "0",
    }
    init_resp = session.get(SEARCH_URL, timeout=20)
    if hasattr(init_resp, "raise_for_status"):
        init_resp.raise_for_status()
    fields = all_inputs(init_resp.text)
    fields.update(base_state)
    fields["ctl00$MainContent$btnSearch"] = "Search"
    list_resp = session.post(SEARCH_URL, data=fields, timeout=30)
    if hasattr(list_resp, "raise_for_status"):
        list_resp.raise_for_status()
    return list_resp.text, base_state


def fetch_sector_profiles(
    session: Any,
    division: dict[str, Any],
    district: dict[str, Any],
    project: dict[str, Any],
    sector: dict[str, Any],
    *,
    with_map: bool = False,
    limit: int | None = None,
    pacer: PolitePacer | None = None,
) -> list[AwcRecord]:
    """Fetch per-AWC profile ``AwcRecord`` items for one MP sector."""
    if pacer:
        pacer.wait()
    list_html, base_state = _search_sector_list(session, division, district, project, sector)
    view_rows = parse_search_results(list_html)
    if limit is not None:
        view_rows = view_rows[:limit]

    out: list[AwcRecord] = []
    for row in view_rows:
        if pacer:
            pacer.wait()
        btn_name = row["button_name"]
        fields = all_inputs(list_html)
        fields.update(base_state)
        fields[f"{btn_name}.x"] = "1"
        fields[f"{btn_name}.y"] = "1"
        prof_resp = session.post(SEARCH_URL, data=fields, timeout=30)
        if hasattr(prof_resp, "raise_for_status"):
            prof_resp.raise_for_status()
        parsed = parse_profile_html(prof_resp.text)

        lat, lon = (None, None)
        if with_map:
            if pacer:
                pacer.wait()
            map_resp = session.get(MAP_URL, timeout=20)
            if hasattr(map_resp, "raise_for_status"):
                map_resp.raise_for_status()
            lat, lon = parse_map_coords(map_resp.text)

        rec_id = f"{sector['value']}|{btn_name}|{row['awc_name']}"
        out.append(
            AwcRecord(
                state="MP",
                record_id=rec_id,
                awc_code="",
                awc_name=row["awc_name"],
                district=district["name"],
                district_code=str(district["value"]),
                project=project["name"],
                project_code=str(project["value"]),
                sector=sector["name"],
                sector_code=str(sector["value"]),
                lat=lat,
                lon=lon,
                source_url=SEARCH_URL,
                extras=parsed,
            )
        )
    return out


def _match_district(item: dict[str, Any], target: str | None) -> bool:
    if not target:
        return True
    needle = target.strip().lower()
    return needle in item["name"].lower() or needle == str(item["value"]).lower()


class MpDirectoryAdapter:
    """``AwcAdapter`` for MP ``awcCodeDownload.aspx`` project directories."""

    state = "MP"
    source_url = DIRECTORY_URL

    def __init__(self, *, include_pii: bool = False) -> None:
        self.include_pii = include_pii

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:
        tasks: list[Task] = []
        for div in list_divisions(session):
            for dist in list_districts(session, str(div["value"])):
                if not _match_district(dist, only_district):
                    continue
                for proj in list_projects(session, str(div["value"]), str(dist["value"])):
                    key = f"{div['value']}|{dist['value']}|{proj['value']}"
                    tasks.append(
                        Task(
                            key=key,
                            payload={"division": div, "district": dist, "project": proj},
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
        if pacer:
            pacer.wait()
        p = task.payload
        return fetch_project_directory(
            session,
            p["division"],
            p["district"],
            p["project"],
            include_pii=self.include_pii,
        )


class MpProfileAdapter:
    """``AwcAdapter`` for MP ``SearchAwc.aspx`` per-AWC profile records."""

    state = "MP"
    source_url = SEARCH_URL

    def __init__(
        self, *, with_map: bool = False, limit_per_sector: int | None = None
    ) -> None:
        self.with_map = with_map
        self.limit_per_sector = limit_per_sector

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:
        tasks: list[Task] = []
        for div in list_divisions(session):
            for dist in list_districts(session, str(div["value"])):
                if not _match_district(dist, only_district):
                    continue
                for proj in list_projects(session, str(div["value"]), str(dist["value"])):
                    for sec in list_sectors(
                        session, str(div["value"]), str(dist["value"]), str(proj["value"])
                    ):
                        key = f"{div['value']}|{dist['value']}|{proj['value']}|{sec['value']}"
                        tasks.append(
                            Task(
                                key=key,
                                payload={
                                    "division": div,
                                    "district": dist,
                                    "project": proj,
                                    "sector": sec,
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
        p = task.payload
        return fetch_sector_profiles(
            session,
            p["division"],
            p["district"],
            p["project"],
            p["sector"],
            with_map=self.with_map,
            limit=self.limit_per_sector,
            pacer=pacer,
        )


def run_directory_harvest(
    out_dir: Path,
    *,
    only_district: str | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    include_pii: bool = False,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised directory harvest through ``commoner_probe.awc``."""
    return run_awc_harvest(
        MpDirectoryAdapter(include_pii=include_pii),
        out_dir,
        only_district=only_district,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        session_factory=session_factory,
        log=log,
    )


def run_profile_harvest(
    out_dir: Path,
    *,
    only_district: str | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    with_map: bool = False,
    limit_per_sector: int | None = None,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised profile harvest through ``commoner_probe.awc``."""
    return run_awc_harvest(
        MpProfileAdapter(with_map=with_map, limit_per_sector=limit_per_sector),
        out_dir,
        only_district=only_district,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        session_factory=session_factory,
        log=log,
    )
