# SPDX-License-Identifier: MIT
"""Himachal Pradesh Himkosh (``himkosh.nic.in``) driven adapter for ``TreasuryAdapter``.

Queries the public HOD allocation and expenditure ASMX JSON API across financial
years and drills down to scheme and CDPO/DDO level, delegating task leases,
atomic gzipped JSONL output, and manifest generation to ``commoner_probe.treasury``.
"""

from __future__ import annotations

import html as _html
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from .aspnet import asmx_call
from .aspnet import options as aspnet_options
from .supervisor import PolitePacer, Task
from .treasury import TreasuryRecord, run_treasury_harvest

BASE_URL = "https://himkosh.nic.in/eHPOLTIS/PublicReports"
HOD_PAGE_URL = f"{BASE_URL}/wfrmHODAllocation.aspx"
ASMX_URL = f"{BASE_URL}/HODAllocation.asmx"
DDO_PAGE_URL = f"{BASE_URL}/wfrmDDOAllocationExpenditure.aspx"

_HOA_KEYS = (
    "demand",
    "major_head",
    "submajor_head",
    "minor_head",
    "sub_head",
    "funding_share",
    "object_head",
    "plan_type",
    "voted_charged",
    "object_name",
)


def parse_hoa_segments(hoa: str) -> dict[str, str]:
    """Split a hyphenated Himkosh Head of Account into structured components."""
    parts = [part.strip() for part in (hoa or "").split("-", 9)]
    padded = parts + [""] * max(0, len(_HOA_KEYS) - len(parts))
    return dict(zip(_HOA_KEYS, padded[: len(_HOA_KEYS)]))


def _select_options(html_text: str, control_name_or_id: str) -> list[tuple[str, str]]:
    direct = aspnet_options(html_text, control_name_or_id, drop=("",))
    if direct:
        return direct
    pattern = re.compile(
        rf'<select[^>]+(?:name|id)=["\'][^"\']*{re.escape(control_name_or_id)}["\'][^>]*>(.*?)</select>',
        re.I | re.S,
    )
    m = pattern.search(html_text)
    if not m:
        return []
    out: list[tuple[str, str]] = []
    for opt_m in re.finditer(
        r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>([^<]*)</option>',
        m.group(1),
        re.I,
    ):
        val = opt_m.group(1).strip()
        label = _html.unescape(opt_m.group(2)).strip()
        if val:
            out.append((val, label))
    return out


def list_fin_years(session: Any) -> list[str]:
    """Return selectable financial year codes from ``wfrmHODAllocation.aspx``."""
    resp = session.get(HOD_PAGE_URL, timeout=20)
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    return [val for val, _label in _select_options(resp.text, "ddlFinYear")]


def list_hods(session: Any) -> list[dict[str, str]]:
    """Return selectable ``{code, name}`` HOD entries from ``wfrmHODAllocation.aspx``."""
    resp = session.get(HOD_PAGE_URL, timeout=20)
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    out: list[dict[str, str]] = []
    for val, label in _select_options(resp.text, "ddlHOD"):
        if val.lower() == "all hod" or label.lower() == "all hod":
            continue
        out.append({"code": val, "name": label})
    return out


def fetch_hod_allocation(
    session: Any, *, fin_year: str, hod: str, unit: str = "0"
) -> list[dict[str, Any]]:
    """Fetch HOD-level allocation and expenditure summary rows."""
    return asmx_call(
        session,
        ASMX_URL,
        "GetHODAllocationExpenditure",
        {"finYear": str(fin_year), "HOD": str(hod), "unit": str(unit)},
        timeout=25,
    )


def fetch_hod_budget_types(
    session: Any, *, fin_year: str, hod: str, unit: str = "0"
) -> list[dict[str, Any]]:
    """Fetch Revenue vs Capital budget breakdown rows for one HOD."""
    return asmx_call(
        session,
        ASMX_URL,
        "GetHODBudgetType",
        {"finYear": str(fin_year), "HOD": str(hod), "unit": str(unit)},
        timeout=25,
    )


def fetch_hod_schemes(
    session: Any, *, fin_year: str, hod: str, plan: str = "Revenue", unit: str = "0"
) -> list[dict[str, Any]]:
    """Fetch scheme/HOA-level allocation and expenditure rows for one HOD and plan type."""
    return asmx_call(
        session,
        ASMX_URL,
        "GetHODSchemeWise",
        {"finYear": str(fin_year), "HOD": str(hod), "unit": str(unit), "plan": str(plan)},
        timeout=30,
    )


def fetch_scheme_ddos(
    session: Any,
    *,
    fin_year: str,
    hod: str,
    plan: str,
    bud_id: str,
    unit: str = "0",
) -> list[dict[str, Any]]:
    """Fetch DDO/CDPO-wise breakdown rows for one scheme ``budId``."""
    return asmx_call(
        session,
        ASMX_URL,
        "GetHODSchemeWiseDDO",
        {
            "finYear": str(fin_year),
            "HOD": str(hod),
            "unit": str(unit),
            "plan": str(plan),
            "budId": str(bud_id),
        },
        timeout=30,
    )


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _split_ddo_label(raw: str) -> tuple[str, str]:
    text = (raw or "").strip()
    m = re.match(r"^([^\s(]+)\s*\((.*)\)\s*$", text)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", text


def parse_scheme_records(
    rows: list[dict[str, Any]],
    *,
    fin_year: str,
    hod: str,
    department: str = "",
    budget_type: str = "Revenue",
    ddos_by_bud_id: dict[str, list[dict[str, Any]]] | None = None,
) -> list[TreasuryRecord]:
    """Convert raw ``GetHODSchemeWise`` (and optional DDO rows) to ``TreasuryRecord`` items."""
    out: list[TreasuryRecord] = []
    for row in rows:
        bud_id = str(row.get("BudId") or "").strip()
        hoa = str(row.get("HOA") or "").strip()
        segs = parse_hoa_segments(hoa)
        btype = str(row.get("BudgetType") or budget_type).strip()
        dept_name = department or segs["demand"]
        scheme_base_extras = {
            "bud_id": bud_id,
            "budget_type": btype,
            "demand": segs["demand"],
            "submajor_head": segs["submajor_head"],
            "sub_head": segs["sub_head"],
            "funding_share": segs["funding_share"],
            "plan_type": segs["plan_type"],
            "voted_charged": segs["voted_charged"],
            "hoa_desc": re.sub(r"<[^>]+>|\s+", " ", str(row.get("HOADesc") or "")).strip(),
        }

        ddo_rows = (ddos_by_bud_id or {}).get(bud_id)
        if ddo_rows is not None and ddo_rows:
            for ddo in ddo_rows:
                ddo_code, ddo_name = _split_ddo_label(str(ddo.get("DDO") or ""))
                rec_id = f"{fin_year}|{hod}|{bud_id}|{ddo_code or ddo_name}"
                out.append(
                    TreasuryRecord(
                        state="HP",
                        record_id=rec_id,
                        fin_year=str(fin_year),
                        grant_or_hod=str(hod),
                        department=dept_name,
                        major_head=segs["major_head"],
                        minor_head=segs["minor_head"],
                        object_head=segs["object_head"],
                        object_name=segs["object_name"],
                        hoa=hoa,
                        ddo_code=ddo_code,
                        ddo_name=ddo_name,
                        allotment_inr=_to_float(ddo.get("Allocation")),
                        expenditure_inr=_to_float(ddo.get("Expenditure")),
                        balance_inr=_to_float(ddo.get("Balance")),
                        utilization_pct=_to_float(ddo.get("Percentage")),
                        source_url=HOD_PAGE_URL,
                        extras={
                            **scheme_base_extras,
                            "scheme_allocation_inr": _to_float(row.get("Allocation")),
                            "scheme_expenditure_inr": _to_float(row.get("Expenditure")),
                        },
                    )
                )
            continue

        rec_id = f"{fin_year}|{hod}|{btype}|{bud_id or hoa}"
        out.append(
            TreasuryRecord(
                state="HP",
                record_id=rec_id,
                fin_year=str(fin_year),
                grant_or_hod=str(hod),
                department=dept_name,
                major_head=segs["major_head"],
                minor_head=segs["minor_head"],
                object_head=segs["object_head"],
                object_name=segs["object_name"],
                hoa=hoa,
                allotment_inr=_to_float(row.get("Allocation")),
                expenditure_inr=_to_float(row.get("Expenditure")),
                balance_inr=_to_float(row.get("Balance")),
                utilization_pct=_to_float(row.get("Percentage")),
                source_url=HOD_PAGE_URL,
                extras=scheme_base_extras,
            )
        )
    return out


class HimkoshAdapter:
    """``TreasuryAdapter`` implementation for Himachal Pradesh Himkosh."""

    state = "HP"
    source_url = HOD_PAGE_URL

    def __init__(
        self,
        *,
        hods: Iterable[str] = ("239",),
        plans: Iterable[str] = ("Revenue",),
        hoa_contains: str | None = None,
        include_ddos: bool = False,
        unit: str = "0",
    ) -> None:
        self.hods = tuple(str(h) for h in hods)
        self.plans = tuple(str(p) for p in plans)
        self.hoa_contains = hoa_contains
        self.include_ddos = include_ddos
        self.unit = str(unit)
        self._hod_names: dict[str, str] = {}

    def seed_tasks(self, session: Any, *, fin_years: Iterable[str] | None = None) -> list[Task]:
        """Seed one task per ``(fin_year, hod, plan)`` combination."""
        hod_entries = list_hods(session)
        self._hod_names = {entry["code"]: entry["name"] for entry in hod_entries}
        years = [str(y) for y in fin_years] if fin_years is not None else list_fin_years(session)
        tasks: list[Task] = []
        for fy in years:
            for hod in self.hods:
                for plan in self.plans:
                    tasks.append(
                        Task(
                            key=f"{fy}|{hod}|{plan}",
                            payload={
                                "fin_year": fy,
                                "hod": hod,
                                "department": self._hod_names.get(hod, ""),
                                "plan": plan,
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
    ) -> list[TreasuryRecord]:
        """Fetch scheme (and optional CDPO/DDO) records for one ``(fin_year, hod, plan)`` task."""
        fy = str(task.payload["fin_year"])
        hod = str(task.payload["hod"])
        plan = str(task.payload.get("plan") or "Revenue")
        department = str(task.payload.get("department") or self._hod_names.get(hod, ""))

        if pacer is not None:
            pacer.wait()
        schemes = fetch_hod_schemes(session, fin_year=fy, hod=hod, plan=plan, unit=self.unit)
        if self.hoa_contains:
            needle = self.hoa_contains.lower()
            schemes = [s for s in schemes if needle in str(s.get("HOA") or "").lower()]

        ddos_by_bud_id: dict[str, list[dict[str, Any]]] | None = None
        if self.include_ddos and schemes:
            ddos_by_bud_id = {}
            for row in schemes:
                bud_id = str(row.get("BudId") or "").strip()
                if not bud_id:
                    continue
                if pacer is not None:
                    pacer.wait()
                ddos_by_bud_id[bud_id] = fetch_scheme_ddos(
                    session, fin_year=fy, hod=hod, plan=plan, bud_id=bud_id, unit=self.unit
                )

        return parse_scheme_records(
            schemes,
            fin_year=fy,
            hod=hod,
            department=department,
            budget_type=plan,
            ddos_by_bud_id=ddos_by_bud_id,
        )


def harvest_himkosh(
    out_dir: Path,
    *,
    fin_years: Iterable[str] | None = None,
    hods: Iterable[str] = ("239",),
    plans: Iterable[str] = ("Revenue",),
    hoa_contains: str | None = None,
    include_ddos: bool = False,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    verify_tls: bool = True,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run supervised Himkosh harvest and write slices + SHA-256 manifest."""
    adapter = HimkoshAdapter(
        hods=hods,
        plans=plans,
        hoa_contains=hoa_contains,
        include_ddos=include_ddos,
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
