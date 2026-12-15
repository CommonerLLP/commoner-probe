# SPDX-License-Identifier: MIT
"""Uttar Pradesh Koshvani (``koshvani.up.nic.in``) driven adapter for ``TreasuryAdapter``.

Handles Koshvani's HTTPS session cookies, optional legacy TLS renegotiation,
``ddlFinYear`` WebForms postback, and blank grant carry-forward in ``GrantObj.aspx``.
"""

from __future__ import annotations

import html as _html
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from .aspnet import all_inputs
from .supervisor import PolitePacer, Task
from .treasury import TreasuryRecord, run_treasury_harvest

BASE_URL = "https://koshvani.up.nic.in"
STATIC_URL = f"{BASE_URL}/KoshvaniStatic.aspx"
GRANT_OBJ_URL = f"{BASE_URL}/KoshReports/GrantObj.aspx"
DDO_EXP_URL = f"{BASE_URL}/KoshReports/DDOExp.aspx"


def _clean_cell(raw_html: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>|\s+", " ", raw_html)).strip()


def _parse_table_rows(html_text: str) -> list[list[str]]:
    out: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        cells = [_clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.I | re.S)]
        if cells:
            out.append(cells)
    return out


def _assert_report_loaded(html_text: str, page_name: str) -> None:
    if "ClearSession.aspx" in html_text or "document.location.href = 'KoshvaniStatic.aspx'" in html_text:
        raise LookupError(f"koshvani: session redirected while loading {page_name}")


def _to_float(val: str) -> float | None:
    cleaned = (val or "").replace(",", "").strip()
    if not cleaned or cleaned in {"-", "--", "NA"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _extract_upto_month(rows: list[list[str]]) -> str:
    for row in rows[:6]:
        joined = " ".join(row)
        m = re.search(r"Upto Month:\s*([A-Za-z]+)", joined, re.I)
        if m:
            return m.group(1)
    return ""


def parse_fin_year_options(html_text: str) -> list[str]:
    """Extract selectable FY values from ``ddlFinYear`` on ``KoshvaniStatic.aspx``."""
    m = re.search(
        r'<select[^>]+(?:name|id)=["\'][^"\']*ddlFinYear["\'][^>]*>(.*?)</select>',
        html_text,
        re.I | re.S,
    )
    if not m:
        return []
    vals: list[str] = []
    for opt_m in re.finditer(r'<option[^>]*value=["\']([^"\']*)["\']', m.group(1), re.I):
        val = opt_m.group(1).strip()
        if val:
            vals.append(val)
    return vals


def init_session(session: Any) -> tuple[str, list[str]]:
    """Open ``KoshvaniStatic.aspx`` to establish cookies and read available FYs."""
    resp = session.get(STATIC_URL, timeout=20)
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    return resp.text, parse_fin_year_options(resp.text)


def select_fin_year(session: Any, home_html: str, fin_year: str) -> str:
    """Switch the active Koshvani session to *fin_year* via WebForms postback."""
    fields = all_inputs(home_html)
    fields["__EVENTTARGET"] = "ddlFinYear"
    fields["__EVENTARGUMENT"] = ""
    fields["ddlFinYear"] = str(fin_year)
    resp = session.post(
        STATIC_URL,
        data=fields,
        headers={"Referer": STATIC_URL},
        timeout=20,
    )
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    return resp.text


def parse_grant_obj_html(
    html_text: str,
    *,
    fin_year: str,
    grant_filter: str | None = None,
    object_filter: str | None = None,
) -> list[TreasuryRecord]:
    """Parse ``GrantObj.aspx`` HTML into canonical ``TreasuryRecord`` items.

    Rows following a grant header omit ``Grant No.`` and ``Dep.Name``; this parser
    carries both forward until the next explicit grant code appears.
    """
    _assert_report_loaded(html_text, "GrantObj.aspx")
    rows = _parse_table_rows(html_text)
    upto_month = _extract_upto_month(rows)
    cur_grant = ""
    cur_dept = ""
    out: list[TreasuryRecord] = []

    for cells in rows:
        if len(cells) < 11:
            continue
        if cells[0].isdigit():
            cur_grant = cells[0].strip()
            cur_dept = cells[1].strip()
        elif cells[0] != "":
            continue

        obj_code = cells[2].strip()
        if not obj_code.isdigit():
            continue
        if grant_filter and cur_grant != str(grant_filter):
            continue
        if object_filter and obj_code != str(object_filter):
            continue

        obj_name = cells[3].strip()
        out.append(
            TreasuryRecord(
                state="UP",
                record_id=f"{fin_year}|grant|{cur_grant}|{obj_code}",
                fin_year=str(fin_year),
                grant_or_hod=cur_grant,
                department=cur_dept,
                object_head=obj_code,
                object_name=obj_name,
                budget_inr=_to_float(cells[4]),
                allotment_inr=_to_float(cells[5]),
                expenditure_inr=_to_float(cells[8]),
                utilization_pct=_to_float(cells[10]),
                source_url=GRANT_OBJ_URL,
                extras={
                    "report": "grant_obj",
                    "exp_state_inr": _to_float(cells[6]),
                    "exp_central_inr": _to_float(cells[7]),
                    "pct_budget": _to_float(cells[9]),
                    "upto_month": upto_month,
                },
            )
        )
    if not rows:
        raise LookupError("koshvani: GrantObj.aspx returned no table rows")
    return out


def parse_ddo_exp_html(
    html_text: str,
    *,
    fin_year: str,
    ddo_filter: str | None = None,
) -> list[TreasuryRecord]:
    """Parse ``DDOExp.aspx`` HTML into canonical ``TreasuryRecord`` items."""
    _assert_report_loaded(html_text, "DDOExp.aspx")
    rows = _parse_table_rows(html_text)
    upto_month = _extract_upto_month(rows)
    out: list[TreasuryRecord] = []
    needle = (ddo_filter or "").lower()

    for cells in rows:
        if len(cells) != 6:
            continue
        ddo_label = cells[0].strip()
        if not ddo_label or ddo_label in {"DDO", "Total", "Grand Total"}:
            continue
        if "-" not in ddo_label:
            continue
        code, name = [part.strip() for part in ddo_label.split("-", 1)]
        if needle and needle not in ddo_label.lower():
            continue
        out.append(
            TreasuryRecord(
                state="UP",
                record_id=f"{fin_year}|ddo|{code}",
                fin_year=str(fin_year),
                grant_or_hod=code,
                department=name,
                ddo_code=code,
                ddo_name=name,
                allotment_inr=_to_float(cells[1]),
                expenditure_inr=_to_float(cells[4]),
                utilization_pct=_to_float(cells[5]),
                source_url=DDO_EXP_URL,
                extras={
                    "report": "ddo_exp",
                    "exp_upto_prev_inr": _to_float(cells[2]),
                    "exp_cur_month_inr": _to_float(cells[3]),
                    "upto_month": upto_month,
                },
            )
        )
    if not rows:
        raise LookupError("koshvani: DDOExp.aspx returned no table rows")
    return out


class KoshvaniAdapter:
    """``TreasuryAdapter`` implementation for Uttar Pradesh Koshvani."""

    state = "UP"
    source_url = STATIC_URL

    def __init__(
        self,
        *,
        report: str = "grant_obj",
        grant_filter: str | None = None,
        object_filter: str | None = None,
        ddo_filter: str | None = None,
    ) -> None:
        if report not in {"grant_obj", "ddo_exp"}:
            raise ValueError(f"Unsupported Koshvani report: {report!r}")
        self.report = report
        self.grant_filter = grant_filter
        self.object_filter = object_filter
        self.ddo_filter = ddo_filter

    def seed_tasks(self, session: Any, *, fin_years: Iterable[str] | None = None) -> list[Task]:
        """Seed one task per ``(fin_year, report)`` slice."""
        if fin_years is not None:
            years = [str(y) for y in fin_years]
        else:
            _home, years = init_session(session)
        return [
            Task(
                key=f"{fy}|{self.report}",
                payload={"fin_year": fy, "report": self.report},
            )
            for fy in years
        ]

    def fetch_task(
        self,
        session: Any,
        task: Task,
        *,
        pacer: PolitePacer | None = None,
    ) -> list[TreasuryRecord]:
        """Initialize session, select financial year, and parse the target Koshvani report."""
        fy = str(task.payload["fin_year"])
        report = str(task.payload.get("report") or self.report)

        if pacer is not None:
            pacer.wait()
        home_html, available = init_session(session)
        if available and fy != available[0]:
            if pacer is not None:
                pacer.wait()
            select_fin_year(session, home_html, fy)

        url = GRANT_OBJ_URL if report == "grant_obj" else DDO_EXP_URL
        if pacer is not None:
            pacer.wait()
        resp = session.get(url, headers={"Referer": STATIC_URL}, timeout=30)
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()

        if report == "grant_obj":
            return parse_grant_obj_html(
                resp.text,
                fin_year=fy,
                grant_filter=self.grant_filter,
                object_filter=self.object_filter,
            )
        return parse_ddo_exp_html(resp.text, fin_year=fy, ddo_filter=self.ddo_filter)


def harvest_koshvani(
    out_dir: Path,
    *,
    fin_years: Iterable[str] | None = None,
    report: str = "grant_obj",
    grant_filter: str | None = None,
    object_filter: str | None = None,
    ddo_filter: str | None = None,
    workers: int = 1,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    legacy_tls: bool = True,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised Koshvani harvest and write slices + SHA-256 manifest."""
    adapter = KoshvaniAdapter(
        report=report,
        grant_filter=grant_filter,
        object_filter=object_filter,
        ddo_filter=ddo_filter,
    )
    return run_treasury_harvest(
        adapter,
        out_dir,
        fin_years=fin_years,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        legacy_tls=legacy_tls,
        session_factory=session_factory,
        log=log,
    )
