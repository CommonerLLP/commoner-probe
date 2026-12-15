# SPDX-License-Identifier: MIT
"""Telangana WDCW AWC Locator (``awc.tgwdcw.in``) driven adapter for ``AwcAdapter``.

Reuses shared WebForms primitives from ``commoner_probe.aspnet`` and delegates all
task scheduling, retries, atomic output, and manifest generation to ``commoner_probe.awc``.
"""

from __future__ import annotations

import html as _html
import re
import threading
from pathlib import Path
from typing import Any, Callable

from .aspnet import options, postback_fields
from .awc import AwcRecord, run_awc_harvest
from .http_client import make_session
from .supervisor import PolitePacer, Task

BASE_URL = "https://awc.tgwdcw.in/"
MODE_PROJECT_SECTOR = "1"
MODE_MANDAL_VILLAGE = "2"
_MODE_TARGETS = {
    MODE_PROJECT_SECTOR: "RadioButtonList1$1",
    MODE_MANDAL_VILLAGE: "RadioButtonList1$0",
}


def parse_photo_timestamp(photo_url: str) -> str:
    """Extract the embedded timestamp token from an AWC photo URL if present."""
    match = re.search(r"/\d+_(\d{12,14})_[^/]+$", photo_url or "")
    return match.group(1) if match else ""


def parse_awc_cards(
    html_text: str,
    *,
    district: str = "",
    district_code: str = "",
    project: str = "",
    project_code: str = "",
    sector: str = "",
    sector_code: str = "",
) -> list[AwcRecord]:
    """Parse ``DataList1`` AWC cards into canonical ``AwcRecord`` objects."""
    codes = {
        int(idx): _html.unescape(val).strip()
        for idx, val in re.findall(r'id=["\']DataList1_lblAWCID_(\d+)["\'][^>]*>([^<]*)<', html_text, re.I)
    }
    names = {
        int(idx): _html.unescape(val).strip()
        for idx, val in re.findall(r'id=["\']DataList1_lblAWCName_(\d+)["\'][^>]*>([^<]*)<', html_text, re.I)
    }
    photos = {
        int(idx): _html.unescape(src).strip()
        for idx, src in re.findall(
            r'id=["\']DataList1_Image1_(\d+)["\'][^>]*src=["\']([^"\']+)["\']', html_text, re.I
        )
    }
    coords: dict[int, tuple[float | None, float | None]] = {}
    for m in re.finditer(
        r'href=["\'][^"\']*destination=([-+]?\d+(?:\.\d+)?),([-+]?\d+(?:\.\d+)?)[^"\']*["\'][^>]*id=["\']DataList1_A1_(\d+)["\']',
        html_text,
        re.I,
    ):
        coords[int(m.group(3))] = (float(m.group(1)), float(m.group(2)))

    indices = sorted(set(codes) | set(names) | set(photos) | set(coords))
    records: list[AwcRecord] = []
    for idx in indices:
        awc_code = codes.get(idx, "")
        photo_url = photos.get(idx, "")
        lat, lon = coords.get(idx, (None, None))
        rec_id = f"{sector_code}|{awc_code}" if (sector_code and awc_code) else (awc_code or f"{sector_code}|{idx}")
        records.append(
            AwcRecord(
                state="TG",
                record_id=rec_id,
                awc_code=awc_code,
                awc_name=names.get(idx, ""),
                district=district,
                district_code=district_code,
                project=project,
                project_code=project_code,
                sector=sector,
                sector_code=sector_code,
                lat=lat,
                lon=lon,
                source_url=BASE_URL,
                extras={
                    "photo_url": photo_url,
                    "photo_timestamp_raw": parse_photo_timestamp(photo_url),
                },
            )
        )
    return records


class TelanganaAwcClient:
    """Stateful ASP.NET WebForms cascade client for ``https://awc.tgwdcw.in/``."""

    def __init__(
        self,
        *,
        url: str = BASE_URL,
        session: Any | None = None,
        session_factory: Callable[[], Any] | None = None,
        verify_tls: bool = True,
    ) -> None:
        self.url = url
        self._factory = session_factory or (lambda: make_session(rate_limit_sec=0.0, verify=verify_tls))
        self.session = session if session is not None else self._factory()
        self.mode: str | None = None
        self._selected_district: str | None = None
        self._selected_project: str | None = None
        self.page = self._get()

    def _get(self) -> str:
        resp = self.session.get(self.url, timeout=20)
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()
        return resp.text

    def _post(self, target: str, selected: dict[str, str]) -> str:
        fields = postback_fields(
            self.page,
            target,
            selected=selected,
            extra={"ToolkitScriptManager1_HiddenField": "", **selected},
            drop_empty_selects=True,
        )
        resp = self.session.post(self.url, data=fields, timeout=25)
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()
        self.page = resp.text
        return self.page

    def reset(self) -> None:
        self.session = self._factory()
        self.mode = None
        self._selected_district = None
        self._selected_project = None
        self.page = self._get()

    def select_mode(self, mode: str = MODE_PROJECT_SECTOR) -> str:
        target = _MODE_TARGETS[mode]
        self._post(target, {"RadioButtonList1": mode})
        self.mode = mode
        self._selected_district = None
        self._selected_project = None
        return self.page

    def list_districts(self) -> list[tuple[str, str]]:
        if self.mode != MODE_PROJECT_SECTOR:
            self.select_mode(MODE_PROJECT_SECTOR)
        return options(self.page, "ddlDistrict")

    def list_projects(self, district_code: str) -> list[tuple[str, str]]:
        if self.mode != MODE_PROJECT_SECTOR:
            self.select_mode(MODE_PROJECT_SECTOR)
        self._post("ddlDistrict", {"RadioButtonList1": MODE_PROJECT_SECTOR, "ddlDistrict": district_code})
        self._selected_district = district_code
        self._selected_project = None
        return options(self.page, "ddlProject")

    def list_sectors(self, district_code: str, project_code: str) -> list[tuple[str, str]]:
        if self._selected_district != district_code:
            self.list_projects(district_code)
        self._post(
            "ddlProject",
            {
                "RadioButtonList1": MODE_PROJECT_SECTOR,
                "ddlDistrict": district_code,
                "ddlProject": project_code,
            },
        )
        self._selected_project = project_code
        return options(self.page, "ddlSector")

    def fetch_sector_awcs(
        self,
        district: tuple[str, str],
        project: tuple[str, str],
        sector: tuple[str, str],
    ) -> list[AwcRecord]:
        d_code, d_name = district
        p_code, p_name = project
        s_code, s_name = sector
        if self._selected_district != d_code or self._selected_project != p_code:
            self.list_sectors(d_code, p_code)
        elif s_code not in {v for v, _ in options(self.page, "ddlSector")}:
            self.list_sectors(d_code, p_code)
        html_text = self._post(
            "ddlSector",
            {
                "RadioButtonList1": MODE_PROJECT_SECTOR,
                "ddlDistrict": d_code,
                "ddlProject": p_code,
                "ddlSector": s_code,
            },
        )
        return parse_awc_cards(
            html_text,
            district=d_name,
            district_code=d_code,
            project=p_name,
            project_code=p_code,
            sector=s_name,
            sector_code=s_code,
        )


class TelanganaLocatorAdapter:
    """``AwcAdapter`` for ``https://awc.tgwdcw.in/``."""

    state = "TG"
    source_url = BASE_URL

    def __init__(self, *, url: str = BASE_URL) -> None:
        self.url = url
        self._clients: dict[int, tuple[Any, TelanganaAwcClient]] = {}
        self._lock = threading.Lock()

    def _client_for(self, session: Any) -> TelanganaAwcClient:
        key = id(session)
        with self._lock:
            entry = self._clients.get(key)
            if entry is not None and entry[0] is session:
                return entry[1]
            client = TelanganaAwcClient(url=self.url, session=session)
            self._clients[key] = (session, client)
            return client

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:
        client = self._client_for(session)
        tasks: list[Task] = []
        for d_code, d_name in client.list_districts():
            if only_district and only_district.strip().lower() not in (d_name.lower(), d_code.lower()):
                continue
            for p_code, p_name in client.list_projects(d_code):
                for s_code, s_name in client.list_sectors(d_code, p_code):
                    tasks.append(
                        Task(
                            key=f"{d_code}|{p_code}|{s_code}",
                            payload={
                                "district": [d_code, d_name],
                                "project": [p_code, p_name],
                                "sector": [s_code, s_name],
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
        if pacer:
            pacer.wait()
        p = task.payload
        return self._client_for(session).fetch_sector_awcs(
            tuple(p["district"]),
            tuple(p["project"]),
            tuple(p["sector"]),
        )


def run_locator_harvest(
    out_dir: Path,
    *,
    only_district: str | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised Telangana AWC locator harvest through ``commoner_probe.awc``."""
    return run_awc_harvest(
        TelanganaLocatorAdapter(),
        out_dir,
        only_district=only_district,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        session_factory=session_factory,
        log=log,
    )
