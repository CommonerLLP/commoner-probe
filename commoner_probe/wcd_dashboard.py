# SPDX-License-Identifier: MIT
"""MWCD Anganwadi Services dashboard adapter and retired APIP pointer list (REQ-0108).

Parses annual SNP and ICDS (General) APIP funds tables from
``https://wcd.gov.in/aganwadi-dashboard`` and state metrics JSON from
``/aganwadi-dashboard-data``. Zero external dependencies.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .http_client import make_session

BASE_URL = "https://wcd.gov.in"
DASHBOARD_URL = f"{BASE_URL}/aganwadi-dashboard"
STATE_DATA_URL = f"{BASE_URL}/aganwadi-dashboard-data"
DEFAULT_YEARS: tuple[int, ...] = tuple(range(2016, 2025))

RETIRED_WCD_APIP_URLS: tuple[dict[str, Any], ...] = (
    {
        "title": "APIP Minutes 2017-18",
        "original_url": "https://wcd.nic.in/sites/default/files/APIP%20Minutes%202017-18%20.pdf",
        "wayback_timestamp": "20210208140544",
        "wayback_replay_url": (
            "https://web.archive.org/web/20210208140544id_/"
            "https://wcd.nic.in/sites/default/files/APIP%20Minutes%202017-18%20.pdf"
        ),
        "expected_bytes": 6267836,
        "pages": 23,
    },
    {
        "title": "APIP 2016-17 MoMs and Approvals",
        "original_url": "http://www.wcd.nic.in:80/sites/default/files/APIP%202016-17-%20MoMs%20and%20Approvals.pdf",
        "wayback_timestamp": "20181123093310",
        "wayback_replay_url": (
            "https://web.archive.org/web/20181123093310id_/"
            "http://www.wcd.nic.in:80/sites/default/files/APIP%202016-17-%20MoMs%20and%20Approvals.pdf"
        ),
        "expected_bytes": 2806825,
    },
    {
        "title": "Final Minutes EPC meeting APIP SAG",
        "original_url": "https://wcd.nic.in/sites/default/files/Final%20Minutes%20EPC%20meeting%20APIP%20SAG_0.pdf",
        "wayback_timestamp": "20200925124326",
        "wayback_replay_url": (
            "https://web.archive.org/web/20200925124326id_/"
            "https://wcd.nic.in/sites/default/files/Final%20Minutes%20EPC%20meeting%20APIP%20SAG_0.pdf"
        ),
        "expected_bytes": 1897960,
    },
)

NUMERIC_METRIC_KEYS: tuple[str, ...] = (
    "anganwadi_centers",
    "operational_anganwadi",
    "govt_comunity_shools_bildings",
    "rented_building",
    "drinking_water_facility",
    "toilet_facility",
    "snp_beneficiaries",
    "pregnant_women",
)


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


def _strip_tags(raw: str) -> str:
    return re.sub(r"<[^>]+>|\s+", " ", raw).replace("&nbsp;", " ").strip()


def _parse_float(value: str) -> float | None:
    cleaned = (value or "").replace(",", "").strip()
    if not cleaned or cleaned in ("-", "—", "NA", "N/A"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    cleaned = str(value).replace(",", "").strip()
    if not cleaned or not re.match(r"^-?\d+$", cleaned):
        return None
    return int(cleaned)


def _http_get_bytes(session: Any, url: str, *, timeout: int = 30) -> tuple[int, bytes]:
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
    return status, raw


def parse_state_options(html_text: str) -> dict[str, str]:
    """Return ``{state_code: state_name}`` from ``<select id=\"sources\">``."""
    match = re.search(r'<select[^>]*id=["\']sources["\'][^>]*>(.*?)</select>', html_text, re.S | re.I)
    if not match:
        return {}
    out: dict[str, str] = {}
    for code, name in re.findall(
        r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>(.*?)</option>',
        match.group(1),
        re.S | re.I,
    ):
        clean_code = code.strip()
        if clean_code:
            out[clean_code] = _strip_tags(name)
    return out


def parse_funds_table(
    html_text: str,
    *,
    selected_year: int,
    source_url: str = "",
) -> list[dict[str, Any]]:
    """Parse 8-column APIP funds rows (in INR lakh) from one dashboard HTML page."""
    url = source_url or f"{DASHBOARD_URL}?selected_year={selected_year}"
    rows: list[dict[str, Any]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S | re.I):
        cells = [_strip_tags(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(cells) != 8:
            continue
        if not (re.match(r"^\d+$", cells[0]) or "total" in cells[1].lower()):
            continue
        snp_util = _parse_float(cells[4])
        gen_util = _parse_float(cells[7])
        rows.append(
            {
                "fy": f"{selected_year}-{selected_year + 1}",
                "selected_year": selected_year,
                "sl_no": cells[0],
                "state_ut": cells[1],
                "snp_apip_approved_lakh": _parse_float(cells[2]),
                "snp_funds_released_lakh": _parse_float(cells[3]),
                "snp_funds_utilized_lakh": snp_util,
                "icds_gen_apip_approved_lakh": _parse_float(cells[5]),
                "icds_gen_funds_released_lakh": _parse_float(cells[6]),
                "icds_gen_funds_utilized_lakh": gen_util,
                "snp_utilization_zero_unreported": snp_util == 0.0,
                "icds_gen_utilization_zero_unreported": gen_util == 0.0,
                "source_url": url,
            }
        )
    if not rows:
        raise LookupError(f"wcd_dashboard: no 8-column funds rows found for selected_year={selected_year}")
    return rows


def parse_state_metrics(
    payload: Mapping[str, Any],
    *,
    state_code: str,
    state_name: str,
    source_url: str = "",
) -> dict[str, Any]:
    """Normalize integer metric fields from ``/aganwadi-dashboard-data`` JSON."""
    metrics: dict[str, int | None] = {}
    for key in NUMERIC_METRIC_KEYS:
        if key in payload:
            metrics[key] = _parse_int(payload[key])
    return {
        "state_code": state_code,
        "state_name": state_name,
        "metrics": metrics,
        "data": dict(payload),
        "source_url": source_url or f"{STATE_DATA_URL}?state_code={state_code}",
    }


def fetch_dashboard_funds(
    session: Any,
    *,
    years: Sequence[int] = DEFAULT_YEARS,
    rate_limit_sec: float = 0.3,
) -> tuple[list[dict[str, Any]], dict[str, str], list[tuple[int, bytes, str]]]:
    """Fetch annual APIP funds pages and return parsed rows, state codes, and raw HTML."""
    all_rows: list[dict[str, Any]] = []
    state_codes: dict[str, str] = {}
    raw_pages: list[tuple[int, bytes, str]] = []
    for idx, yr in enumerate(years):
        if idx > 0 and rate_limit_sec > 0:
            time.sleep(rate_limit_sec)
        url = f"{DASHBOARD_URL}?selected_year={yr}"
        _, raw = _http_get_bytes(session, url)
        html_text = raw.decode("utf-8", "replace")
        if not state_codes:
            state_codes = parse_state_options(html_text)
        all_rows.extend(parse_funds_table(html_text, selected_year=yr, source_url=url))
        raw_pages.append((yr, raw, url))
    return all_rows, state_codes, raw_pages


def fetch_state_metrics(
    session: Any,
    state_codes: Mapping[str, str],
    *,
    rate_limit_sec: float = 0.2,
) -> list[dict[str, Any]]:
    """Fetch ``/aganwadi-dashboard-data`` JSON payloads for each state code."""
    results: list[dict[str, Any]] = []
    ordered = sorted(state_codes.items(), key=lambda item: (item[0] != "all", item[0]))
    for idx, (code, name) in enumerate(ordered):
        if idx > 0 and rate_limit_sec > 0:
            time.sleep(rate_limit_sec)
        url = f"{STATE_DATA_URL}?state_code={code}"
        try:
            _, raw = _http_get_bytes(session, url)
            payload = json.loads(raw.decode("utf-8", "replace"))
            if not isinstance(payload, dict):
                raise ValueError(f"Expected JSON object, got {type(payload).__name__}")
            results.append(parse_state_metrics(payload, state_code=code, state_name=name, source_url=url))
        except Exception as exc:  # noqa: BLE001
            results.append(
                {
                    "state_code": code,
                    "state_name": name,
                    "error": repr(exc),
                    "source_url": url,
                }
            )
    return results


def _write_sha256_tree_manifest(out_dir: Path) -> Path:
    lines: list[str] = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.txt":
            lines.append(f"{_sha256_file(path)}  {path.relative_to(out_dir).as_posix()}")
    manifest_path = out_dir / "MANIFEST.txt"
    _atomic_write_text(manifest_path, ("\n".join(lines) + "\n") if lines else "")
    return manifest_path


def run_dashboard_harvest(
    out_dir: Path,
    *,
    years: Sequence[int] = DEFAULT_YEARS,
    include_state_metrics: bool = True,
    verify_tls: bool = True,
    rate_limit_sec: float = 0.3,
    session: Any | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Download MWCD dashboard funds and state metrics with atomic manifests."""
    out_dir = Path(out_dir)
    html_dir = out_dir / "html"
    html_dir.mkdir(parents=True, exist_ok=True)

    active_session = session if session is not None else make_session(rate_limit_sec=0.0, verify=verify_tls)
    funds_rows, state_codes, raw_pages = fetch_dashboard_funds(
        active_session,
        years=years,
        rate_limit_sec=rate_limit_sec,
    )

    manifest_rows: list[dict[str, Any]] = []
    for yr, raw, url in raw_pages:
        html_path = html_dir / f"dashboard_{yr}.html"
        _atomic_write_bytes(html_path, raw)
        manifest_rows.append(
            {
                "kind": "wcd_dashboard_html",
                "selected_year": yr,
                "fy": f"{yr}-{yr + 1}",
                "file": html_path.relative_to(out_dir).as_posix(),
                "bytes": len(raw),
                "sha256": _sha256_bytes(raw),
                "source_url": url,
                "fetched_at": _now_iso(),
            }
        )
        if log:
            log(f"saved dashboard_{yr}.html ({len(raw)} B)")

    funds_jsonl = out_dir / "funds.jsonl"
    _atomic_write_text(
        funds_jsonl,
        "\n".join(json.dumps(row, ensure_ascii=False) for row in funds_rows) + "\n",
    )

    funds_csv = out_dir / "funds.csv"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(funds_rows[0].keys()))
    writer.writeheader()
    writer.writerows(funds_rows)
    _atomic_write_text(funds_csv, buf.getvalue())

    manifest_rows.append(
        {
            "kind": "wcd_dashboard_funds",
            "file": funds_jsonl.relative_to(out_dir).as_posix(),
            "csv_file": funds_csv.relative_to(out_dir).as_posix(),
            "rows": len(funds_rows),
            "sha256": _sha256_file(funds_jsonl),
            "fetched_at": _now_iso(),
        }
    )

    metrics_rows: list[dict[str, Any]] = []
    metrics_path: Path | None = None
    if include_state_metrics and state_codes:
        metrics_rows = fetch_state_metrics(active_session, state_codes, rate_limit_sec=min(rate_limit_sec, 0.2))
        metrics_path = out_dir / "state_metrics.jsonl"
        _atomic_write_text(
            metrics_path,
            "\n".join(json.dumps(row, ensure_ascii=False) for row in metrics_rows) + "\n",
        )
        manifest_rows.append(
            {
                "kind": "wcd_dashboard_state_metrics",
                "file": metrics_path.relative_to(out_dir).as_posix(),
                "rows": len(metrics_rows),
                "ok": sum(1 for r in metrics_rows if "error" not in r),
                "sha256": _sha256_file(metrics_path),
                "fetched_at": _now_iso(),
            }
        )

    manifest_jsonl = out_dir / "manifest.jsonl"
    _atomic_write_text(
        manifest_jsonl,
        "\n".join(json.dumps(row, ensure_ascii=False) for row in manifest_rows) + "\n",
    )
    manifest_txt = _write_sha256_tree_manifest(out_dir)
    return {
        "funds_rows": len(funds_rows),
        "state_metrics_rows": len(metrics_rows),
        "funds_jsonl_path": funds_jsonl,
        "funds_csv_path": funds_csv,
        "state_metrics_path": metrics_path,
        "manifest_jsonl_path": manifest_jsonl,
        "manifest_path": manifest_txt,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MWCD Anganwadi Services dashboard adapter")
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument("--years", default="2016-2024", help="Year range, e.g. 2016-2024 or 2017,2018")
    parser.add_argument("--no-state-metrics", action="store_true")
    parser.add_argument("--rate", type=float, default=0.3)
    parser.add_argument("--insecure", action="store_true", help="Disable TLS verification explicitly")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if "-" in args.years and "," not in args.years:
        start, end = [int(p.strip()) for p in args.years.split("-", 1)]
        years = tuple(range(start, end + 1))
    else:
        years = tuple(int(p.strip()) for p in args.years.split(",") if p.strip())

    result = run_dashboard_harvest(
        Path(args.out),
        years=years,
        include_state_metrics=not args.no_state_metrics,
        verify_tls=not args.insecure,
        rate_limit_sec=args.rate,
    )
    print(json.dumps({"funds_rows": result["funds_rows"], "state_metrics_rows": result["state_metrics_rows"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
