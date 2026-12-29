# SPDX-License-Identifier: MIT
"""Bihar's register of visits to Anganwadi centres (``ProgressReport3.aspx``).

One report returns every visit in one project for one financial year. That is far
cheaper than a page per centre, and it adds the inspector's login and the point
where the visit was recorded.

A failed page and an empty report look alike here. A local copy of this fetcher
saved 211 failed pages as finished empty files. So a report counts as blank only
when its table says "No Record Available". Any other page without visits is an
error, and no file is written for it.

The page prints back the project and the dates it used. Both must match the
request, because the portal can answer with another project's report.

Two columns are left out: the photo and map buttons (``फोटो``, ``View On Map``).
They hold no text, only buttons that need another request.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .aspnet import all_inputs
from .base import append_jsonl
from .bihar_aangan import (
    BASE_URL,
    _GridViewExtractor,
    _now_iso,
    _sha256_file,
    list_districts,
    list_projects,
)
from .gridview import stated_blank
from .http_client import make_session, read_capped_response

REPORT_URL = f"{BASE_URL}/eAccount/Common/Reports/ProgressReport3.aspx"
TABLE_ID = "ctl00_MainContent_GridView1"
FORM = "ctl00$MainContent$"
# One project-year took 178 seconds and 45 MB.
REPORT_TIMEOUT = 300
ATTEMPTS = 2
REFRESH_DAYS = 7  # how long a file of the current financial year stays good
_IST = timezone(timedelta(hours=5, minutes=30))

# (field, header text), in the order of the page. None marks a column that is
# checked but not kept.
COLUMNS: tuple[tuple[str | None, str], ...] = (
    (None, "क्र. सं."),
    ("district_project_sector", "District / Project / Sector"),
    ("awc_raw", "केन्द्र का नाम"),
    ("centre_open", "केन्द्र खुला है या नहीं"),
    ("food_cooked", "भोजन बना है या नहीं"),
    ("children_enrolled", "नामांकित बच्चो की संख्या"),
    ("morning_snacks_daily", "(Morning Snacks) प्रतिदिन दिया जाता है"),
    ("service_level", "केन्द्र द्वारा दी जा रही विभिन्न सेवाओं का स्तर"),
    ("food_per_menu", "मेनू के अनुसार भोजन बना है या नहीं"),
    ("children_present", "निरीक्षण के समय उपस्थित बच्चो की संख्या"),
    ("remark", "अभियुक्ति"),
    ("inspected_at_mobile", "जाँच की तिथि / समय (Mobile)"),
    ("inspected_at_gps", "जाँच की तिथि / समय (GPS)"),
    ("fy_printed", "वित्तीय वर्ष"),
    ("uploaded_at", "अपलोड दिनांक"),
    ("inspector_userid", "व्यक्ति द्वारा निरीक्षण किया"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    (None, "फोटो"),
    (None, "View On Map"),
)


class ReportPageError(RuntimeError):
    """The page is neither a list of visits nor a stated blank."""


def fy_dates(fy: str) -> tuple[str, str]:
    """``("01-Apr-2025", "31-Mar-2026")`` for ``"2526"``."""
    if not re.fullmatch(r"[0-9]{4}", fy) or (int(fy[:2]) + 1) % 100 != int(fy[2:]):
        raise ValueError(f"{fy!r} is not a financial year such as 2526")
    return f"01-Apr-20{fy[:2]}", f"31-Mar-20{fy[2:]}"


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _selected(page: str, control: str) -> str:
    select = re.search(
        r'<select[^>]*name="%s".*?</select>' % re.escape(FORM + control), page, re.S)
    for option in re.findall(r"<option[^>]*>", select.group(0)) if select else []:
        if re.search(r"\bselected\b", option):
            value = re.search(r'value="([^"]*)"', option)
            return value.group(1) if value else ""
    return ""


def parse_report(page: str, fy: str, district_code: str, project_code: str) -> list[dict[str, Any]]:
    """The visits on one report page. An empty list means a stated blank.

    Raises ``ReportPageError`` for any page that cannot be trusted.
    """
    if "</html>" not in page[-2000:].lower():
        raise ReportPageError(f"page cut short at {len(page)} characters")
    inputs = all_inputs(page)
    shown = (_selected(page, "ddlProject"), inputs.get(FORM + "txtFromDate"),
             inputs.get(FORM + "txtToDate"))
    asked = (project_code, *fy_dates(fy))
    if shown != asked:
        raise ReportPageError(f"page answers {shown}, not {asked}")

    parser = _GridViewExtractor()
    parser.feed(page)
    table = next((t for t in parser.tables if t["id"] == TABLE_ID), None)
    if table is None:
        raise ReportPageError("page has no report table")
    header, rows = table["headers"], table["rows"]
    if len(rows) == 1 and len(rows[0]) == 1 and stated_blank(f"<tr><td>{rows[0][0]}</td></tr>"):
        return []
    if not rows:
        raise ReportPageError("report table has no rows and does not say that it is blank")
    expected = [_norm(text) for _, text in COLUMNS]
    if [_norm(cell) for cell in header] != expected:
        raise ReportPageError(f"report columns changed: {header}")
    odd = [row for row in rows if len(row) != len(COLUMNS)]
    if odd:
        raise ReportPageError(f"{len(odd)} of {len(rows)} rows have the wrong width")

    visits = []
    for row in rows:
        code = re.search(r"(?<![0-9])[0-9]{11}(?![0-9])", row[2])
        visits.append({
            "fy": fy, "district_code": district_code, "project_code": project_code,
            **{field: cell for (field, _), cell in zip(COLUMNS, row) if field},
            "awc_code": code.group(0) if code else "",
        })
    return visits


def fetch_report(session: Any, fy: str, district_code: str, project_code: str) -> str:
    """Walk the form as a person does: open it, pick a district, a project, then ask."""
    def read(resp: Any) -> str:
        resp.raise_for_status()
        return read_capped_response(resp).decode("utf-8", "replace")

    def post(page: str, target: str, chosen: dict[str, str], timeout: int = 60, **once: int) -> str:
        rendered = {k: v for k, v in all_inputs(page).items() if f'name="{k}"' in page}
        body = {**rendered, "__EVENTTARGET": target, "__EVENTARGUMENT": "", **chosen}
        return read(session.post(REPORT_URL, data=body, timeout=timeout, stream=True, **once))

    page = read(session.get(REPORT_URL, timeout=60, stream=True))
    chosen = {FORM + "ddlDistrict": district_code}
    page = post(page, FORM + "ddlDistrict", chosen)
    chosen[FORM + "ddlProject"] = project_code
    page = post(page, FORM + "ddlProject", chosen)
    start, end = fy_dates(fy)
    chosen.update({
        FORM + "ddlSector": "0", FORM + "ddlAWC": "0", FORM + "ddlRole": "0",
        FORM + "txtFromDate": start, FORM + "txtToDate": end,
        FORM + "btnShowReport": "Show Report",
    })
    # One silent report costs five minutes. harvest_visits asks again by itself, so
    # retries here as well would hold the portal for half an hour.
    return post(page, "", chosen, timeout=REPORT_TIMEOUT, max_attempts=1)


def _rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # a blank line, or one that a stopped run cut short
            continue
    return rows


def _append(path: Path, row: dict[str, Any]) -> None:
    append_jsonl(path, row)


def _write_visits(dest: Path, visits: Iterable[dict[str, Any]]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with gzip.open(part, "wt", encoding="utf-8") as handle:
        for visit in visits:
            handle.write(json.dumps(visit, ensure_ascii=False) + "\n")
    os.replace(part, dest)


def _is_out_of_date(dest: Path, fy: str, fetched_at: str | None, now: datetime) -> bool:
    """True when the file was saved before its year ended, and the year has moved on.

    A run over the whole state takes days, so a file of the current year stays good
    for a week. After the year ends, any file saved before then is fetched again.
    """
    # A copied file can lose its date, so the manifest's own date comes first.
    saved = (datetime.fromisoformat(fetched_at.replace("Z", "+00:00")) if fetched_at
             else datetime.fromtimestamp(dest.stat().st_mtime, _IST))
    year_end = datetime(2000 + int(fy[2:]), 4, 1, tzinfo=_IST)
    return saved < year_end and (now >= year_end or now - saved > timedelta(days=REFRESH_DAYS))


def _is_done(dest: Path, stated: bool) -> bool:
    """A file with visits is done. An empty file is done only if the portal said so."""
    if not dest.is_file():
        return False
    if stated:
        return True
    return _holds_visits(dest)


def _holds_visits(dest: Path) -> bool:
    try:
        with gzip.open(dest, "rt", encoding="utf-8") as handle:
            return bool(handle.readline())
    except (OSError, EOFError):
        return False


def find_projects(session: Any, districts: Sequence[str] | None) -> list[tuple[str, str]]:
    """``(district_code, project_code)`` pairs, for these district codes or for all."""
    known = [d["district_code"] for d in list_districts(session)]
    unknown = sorted(set(districts or ()) - set(known))
    if unknown:
        raise ValueError(f"no such district code: {', '.join(unknown)}")
    return [(code, project["project_code"])
            for code in known if districts is None or code in districts
            for project in list_projects(session, code)]


def harvest_visits(
    out_dir: Path,
    projects: Sequence[tuple[str, str]],
    fys: Sequence[str],
    *,
    session: Any = None,
    rate_limit_sec: float = 1.0,
    verify_tls: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] = lambda: datetime.now(_IST),
    log: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Save one file for each project and year, one request at a time.

    Files go to ``slices/<fy>/<district>_<project>.jsonl.gz``. The portal's own
    blanks are listed in ``confirmed_blank.jsonl`` and failures in ``errors.jsonl``.
    A second run fetches what failed, and any empty file that the portal did not
    call blank. It also fetches a year again that was not over when it was saved.
    """
    for fy in fys:
        fy_dates(fy)
    for code in {code for pair in projects for code in pair}:
        # The codes come from the portal and become part of a file name.
        if not re.fullmatch(r"[0-9]{1,12}", code):
            raise ValueError(f"{code!r} is not a district or project code")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    session = session or make_session(rate_limit_sec=rate_limit_sec, verify=verify_tls)
    blanks_path = out_dir / "confirmed_blank.jsonl"
    blanks = {(b["fy"], b["project_code"]) for b in _rows(blanks_path)}
    fetched = {row["file"]: row["fetched_at"] for row in _rows(out_dir / "manifest.jsonl")
               if row.get("kind") == "bihar_aangan_visit_slice"}
    counts = {"saved": 0, "blank": 0, "skipped": 0, "errors": 0, "visits": 0}

    for district_code, project_code in projects:
        for fy in fys:
            unit = {"fy": fy, "district_code": district_code, "project_code": project_code}
            dest = out_dir / "slices" / fy / f"{district_code}_{project_code}.jsonl.gz"
            done = _is_done(dest, (fy, project_code) in blanks)
            if done and not _is_out_of_date(
                    dest, fy, fetched.get(dest.relative_to(out_dir).as_posix()), now_fn()):
                counts["skipped"] += 1
                continue
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    visits = parse_report(
                        fetch_report(session, fy, district_code, project_code),
                        fy, district_code, project_code)
                    if not visits and dest.is_file() and _holds_visits(dest):
                        raise ValueError("the portal now says blank, and the saved file holds visits. "
                                         "The file is unchanged")
                    break
                except Exception as exc:  # noqa: BLE001 - one unit must not stop the run
                    error = f"{type(exc).__name__}: {exc}"
                    if attempt < ATTEMPTS:
                        sleep_fn(5.0 * attempt)
            else:
                counts["errors"] += 1
                _append(out_dir / "errors.jsonl", {**unit, "error": error, "failed_at": _now_iso()})
                if log:
                    log(f"FAILED {fy} {district_code}_{project_code}: {error}")
                continue
            _write_visits(dest, visits)
            if not visits and (fy, project_code) not in blanks:
                _append(blanks_path, unit)
                blanks.add((fy, project_code))
            elif visits and (fy, project_code) in blanks:
                blanks.remove((fy, project_code))
                kept = [b for b in _rows(blanks_path) if (b["fy"], b["project_code"]) != (fy, project_code)]
                part = blanks_path.with_name(blanks_path.name + ".part")
                part.write_text("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in kept), encoding="utf-8")
                os.replace(part, blanks_path)
            counts["saved" if visits else "blank"] += 1
            counts["visits"] += len(visits)
            _append(out_dir / "manifest.jsonl", {
                "kind": "bihar_aangan_visit_slice", **unit,
                "file": dest.relative_to(out_dir).as_posix(), "bytes": dest.stat().st_size,
                "sha256": _sha256_file(dest), "rows": len(visits), "stated_blank": not visits,
                "source_url": REPORT_URL, "fetched_at": _now_iso(),
            })
            if log:
                log(f"{fy} {district_code}_{project_code}: {len(visits)} visits")
    return counts
