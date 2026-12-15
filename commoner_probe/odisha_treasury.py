# SPDX-License-Identifier: MIT
"""Odisha iFMS (``odishatreasury.gov.in``) driven adapter for ``TreasuryAdapter``.

Queries public DDO List-of-Values codes and monthly DDO allotment/expenditure
PDF reports through ``DdoReportServerExp.do`` and ``/reports/generate``. The
CAPTCHA-gated citizen beneficiary lookup stays out of scope.
"""

from __future__ import annotations

import gzip
import html as _html
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlencode

from .supervisor import PolitePacer, Task
from .treasury import TreasuryRecord, run_treasury_harvest

BASE_URL = "https://www.odishatreasury.gov.in/webportal"
MONTHLY_REPORT_URL = f"{BASE_URL}/MonthlyReport.do?rconfig=DDO&reportId=2"
LOV_URL = f"{BASE_URL}/Lov"
LOV_BODY_URL = f"{BASE_URL}/files/BodyFrame.jsp"
DDO_EXP_REPORT_URL = f"{BASE_URL}/DdoReportServerExp.do"

_COA_RE = re.compile(r"^(\d{2}-\d{4}-\d{2}-\d{3}-\d{4}-\d{5}-\d{3}-\d{2}-\d+-\d+)$")
_LINE_RE = re.compile(
    r"^(\d{2}-[A-Za-z]{3}-\d{2})\s+(\S+)\s+(\d+)\s+"
    r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)\s+"
    r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)$"
)


def _decode_response_bytes(resp: Any) -> bytes:
    raw = getattr(resp, "content", None)
    if raw is None:
        raw = str(getattr(resp, "text", "")).encode("utf-8", errors="replace")
    if isinstance(raw, str):
        raw = raw.encode("utf-8", errors="replace")
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    return raw


def _decode_html(resp: Any) -> str:
    raw = _decode_response_bytes(resp)
    return raw.decode("utf-8", errors="replace")


def parse_ddo_lov_html(
    html_text: str, *, name_contains: str | None = None
) -> list[dict[str, str]]:
    """Parse Odisha iFMS ``BodyFrame.jsp`` DDO LOV rows into clean code/name dicts."""
    needle = (name_contains or "").lower()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        tds = [
            _html.unescape(re.sub(r"<[^>]+>", "", td)).replace("\xa0", " ").strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.I | re.S)
        ]
        if len(tds) < 2:
            continue
        code, name = tds[0], tds[1]
        if not code or code.lower() in {"code", "ddo code"}:
            continue
        if needle and needle not in name.lower():
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append({"ddo_code": code, "ddo_name": name})
    return out


def fetch_ddo_codes(
    session: Any, *, fin_year: str = "2025", name_contains: str | None = None
) -> list[dict[str, str]]:
    """Open the DDO LOV frameset and return clean DDO code/name dictionaries."""
    r1 = session.get(f"{LOV_URL}?item=ALL_DDOS&SQL1={fin_year}", timeout=20)
    if hasattr(r1, "raise_for_status"):
        r1.raise_for_status()
    r2 = session.get(LOV_BODY_URL, timeout=30)
    if hasattr(r2, "raise_for_status"):
        r2.raise_for_status()
    return parse_ddo_lov_html(_decode_html(r2), name_contains=name_contains)


def extract_report_redirect(html_text: str) -> str:
    """Extract the ``/reports/generate?reportParams=...`` redirect URL from report utility HTML."""
    m = re.search(r'window\.location\.href\s*=\s*["\']([^"\']+)["\']', html_text, re.I)
    if not m:
        raise LookupError("odisha_treasury: expected report redirect URL not found")
    return m.group(1).strip()


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Validate PDF magic bytes and extract layout text via ``pdftotext``."""
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("odisha_treasury: expected PDF payload starting with %PDF")
    proc = subprocess.run(
        ["pdftotext", "-layout", "-", "-"],
        input=pdf_bytes,
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def build_ddo_exp_url(
    *,
    ddo_code: str,
    from_date: str,
    to_date: str,
    fin_year: str,
    major_head: str = "2235",
    sub_major_head: str = "%",
    minor_head: str = "%",
    sub_head: str = "%",
    detail_head: str = "%",
    object_head: str = "%",
    plan_status: str = "%",
    demand_number: str = "%",
) -> str:
    """Build a ``DdoReportServerExp.do`` query URL matching Odisha iFMS JS parameters."""
    params = urlencode(
        {
            "p_ddo_code": ddo_code,
            "p_from_date": from_date,
            "p_to_date": to_date,
            "p_major_head": major_head,
            "p_sub_major_head": sub_major_head,
            "p_minor_head": minor_head,
            "p_sub_head": sub_head,
            "p_detail_head": detail_head,
            "p_object_head": object_head,
            "p_plan": plan_status,
            "p_demand_number": demand_number,
            "p_fin_year_from": fin_year,
            "output": "pdf",
        }
    )
    return f"{DDO_EXP_REPORT_URL}?{params}"


def parse_ddo_exp_pdf_text(
    text: str,
    *,
    fin_year: str,
    ddo_code: str = "",
    ddo_name: str = "",
    source_url: str = "",
) -> list[TreasuryRecord]:
    """Parse ``DdoReportServerExp.do`` PDF layout text into ``TreasuryRecord`` items."""
    cur_code = ddo_code
    cur_name = ddo_name
    cur_coa = ""
    out: list[TreasuryRecord] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        ddo_m = re.match(r"^DDO Code\s*&\s*Designation:\s*(\S+)\s+(.*)$", line, re.I)
        if ddo_m:
            cur_code = ddo_m.group(1).strip()
            cur_name = re.sub(r"\s+", " ", ddo_m.group(2)).strip()
            continue

        coa_m = _COA_RE.match(line)
        if coa_m:
            cur_coa = coa_m.group(1)
            continue

        line_m = _LINE_RE.match(line)
        if line_m and cur_coa:
            allot_date, allot_id, serial_no, allotted, expenditure, surrender, deduct, balance = (
                line_m.groups()
            )
            parts = cur_coa.split("-")
            demand = parts[0]
            major = parts[1]
            minor = parts[3]
            obj_head = parts[6]
            allot_val = float(allotted)
            exp_val = float(expenditure)
            bal_val = float(balance)
            util = round((exp_val / allot_val) * 100.0, 2) if allot_val else 0.0
            rec_id = f"{fin_year}|{cur_code}|{cur_coa}|{allot_id}|{serial_no}"
            out.append(
                TreasuryRecord(
                    state="OD",
                    record_id=rec_id,
                    fin_year=str(fin_year),
                    grant_or_hod=demand,
                    department=cur_name,
                    major_head=major,
                    minor_head=minor,
                    object_head=obj_head,
                    hoa=cur_coa,
                    ddo_code=cur_code,
                    ddo_name=cur_name,
                    allotment_inr=allot_val,
                    expenditure_inr=exp_val,
                    balance_inr=bal_val,
                    utilization_pct=util,
                    source_url=source_url or DDO_EXP_REPORT_URL,
                    extras={
                        "allot_date": allot_date,
                        "allot_id": allot_id,
                        "serial_no": serial_no,
                        "submajor_head": parts[2],
                        "sub_head": parts[4],
                        "detail_head": parts[5],
                        "surrender_inr": float(surrender),
                        "deduct_inr": float(deduct),
                    },
                )
            )
    return out


class OdishaTreasuryAdapter:
    """``TreasuryAdapter`` implementation for Odisha iFMS monthly DDO expenditure PDFs."""

    state = "OD"
    source_url = MONTHLY_REPORT_URL

    def __init__(
        self,
        *,
        ddo_codes: Iterable[str] | None = None,
        ddo_name_contains: str | None = "Child Development Project Officer",
        major_head: str = "2235",
        demand_number: str = "%",
        minor_head: str = "%",
        object_head: str = "%",
        plan_status: str = "%",
        from_date: str | None = None,
        to_date: str | None = None,
        pdf_text_extractor: Callable[[bytes], str] | None = None,
    ) -> None:
        self.ddo_codes = [str(c).strip() for c in ddo_codes] if ddo_codes is not None else None
        self.ddo_name_contains = ddo_name_contains
        self.major_head = str(major_head)
        self.demand_number = str(demand_number)
        self.minor_head = str(minor_head)
        self.object_head = str(object_head)
        self.plan_status = str(plan_status)
        self.from_date = from_date
        self.to_date = to_date
        self._extract_text = pdf_text_extractor or extract_pdf_text

    def seed_tasks(self, session: Any, *, fin_years: Iterable[str] | None = None) -> list[Task]:
        """Seed one task per ``(fin_year, ddo_code)``."""
        years = [str(y) for y in fin_years] if fin_years is not None else ["2025"]
        tasks: list[Task] = []
        for fy in years:
            if self.ddo_codes is not None:
                ddos = [{"ddo_code": code, "ddo_name": ""} for code in self.ddo_codes]
            else:
                ddos = fetch_ddo_codes(session, fin_year=fy, name_contains=self.ddo_name_contains)
            for entry in ddos:
                code = entry["ddo_code"]
                tasks.append(
                    Task(
                        key=f"{fy}|{code}",
                        payload={"fin_year": fy, "ddo_code": code, "ddo_name": entry["ddo_name"]},
                    )
                )
        return tasks

    def fetch_task(
        self,
        session: Any,
        task: Task,
        *,
        pacer: PolitePacer | None = None,
    ) -> list[TreasuryRecord]:
        """Fetch and parse one DDO monthly expenditure PDF for one financial year."""
        fy = str(task.payload["fin_year"])
        ddo_code = str(task.payload["ddo_code"])
        ddo_name = str(task.payload.get("ddo_name") or "")
        yr_num = int(fy)
        from_date = self.from_date or f"01/04/{yr_num}"
        to_date = self.to_date or f"31/03/{yr_num + 1}"

        report_url = build_ddo_exp_url(
            ddo_code=ddo_code,
            from_date=from_date,
            to_date=to_date,
            fin_year=fy,
            major_head=self.major_head,
            minor_head=self.minor_head,
            object_head=self.object_head,
            plan_status=self.plan_status,
            demand_number=self.demand_number,
        )
        if pacer is not None:
            pacer.wait()
        r1 = session.get(report_url, timeout=25)
        if hasattr(r1, "raise_for_status"):
            r1.raise_for_status()
        gen_url = extract_report_redirect(_decode_html(r1))

        if pacer is not None:
            pacer.wait()
        r2 = session.get(gen_url, timeout=30)
        if hasattr(r2, "raise_for_status"):
            r2.raise_for_status()
        pdf_bytes = _decode_response_bytes(r2)
        text = self._extract_text(pdf_bytes)
        return parse_ddo_exp_pdf_text(
            text,
            fin_year=fy,
            ddo_code=ddo_code,
            ddo_name=ddo_name,
            source_url=report_url,
        )


def harvest_odisha_treasury(
    out_dir: Path,
    *,
    fin_years: Iterable[str] | None = ("2025",),
    ddo_codes: Iterable[str] | None = None,
    ddo_name_contains: str | None = "Child Development Project Officer",
    major_head: str = "2235",
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised Odisha iFMS harvest and write slices + SHA-256 manifest."""
    adapter = OdishaTreasuryAdapter(
        ddo_codes=ddo_codes,
        ddo_name_contains=ddo_name_contains,
        major_head=major_head,
    )
    return run_treasury_harvest(
        adapter,
        out_dir,
        fin_years=fin_years,
        workers=workers,
        rate_limit_sec=rate_limit_sec,
        verify_tls=verify_tls,
        session_factory=session_factory,
        log=log,
    )
