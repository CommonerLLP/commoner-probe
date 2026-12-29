# SPDX-License-Identifier: MIT
"""Acquire one verbatim floor-debate PDF for each sitting day.

CONTEXT
=======
The Lok Sabha and Rajya Sabha Secretariats operate the sources.
The hosts are sansad.in and rsdoc.nic.in.
The API serves one PDF for each sitting day. It serves no per-speaker JSON.

Roadmap source (README "Upcoming"): the day-by-day record of Lok Sabha floor
proceedings. The live API serves one PDF transcript per *sitting day* (not the
structured per-speaker JSON the README imagined) — so this is a per-day document
acquisition (sibling of the dmft/budget "source file" probes), topic-less, with
the verbatim-text/speaker extraction left to a downstream Layer-1 step.

Lok Sabha contract (captured live via the debates page's network calls):

    # 1. enumerate sitting dates per Lok Sabha / session:
    GET https://sansad.in/api_ls/business/AllLoksabhaAndSessionDates
        -> [{"loksabha": 18, "sessions": [{"sessionNo": 7,
              "dates": ["28/01/2026", ...]}]}, ...]   # dates are DD/MM/YYYY

    # 2. fetch one day's transcript PDF:
    GET https://sansad.in/api_ls/debate/text-of-debate
        ?loksabha=18&sessionNo=7&debateDate=1/28/2026&locale=en   # date is M/D/YYYY
        -> {"pdfUrl": "https://sansad.in/getFile/dms/fetch/...?source=dsp2"}
           (or {} when no transcript exists for that day)

Rajya Sabha contract (captured live via the debates/verbatim page's network
calls):

    # 1. enumerate sitting dates per Rajya Sabha session:
    GET https://sansad.in/api_rs/business/sessionDates
        -> [{"session": 270, "sittingDates": ["28/01/2026", ...]}, ...]

    # 2. fetch one day's verbatim transcript PDFs:
    GET https://rsdoc.nic.in/business/BusinessVerbatim
        ?ses_no=270&ses_dt=28/01/2026
        -> [{"FileUrl": ".../Full Day//28.01 Full Day.pdf", "Time": "Full Day"}, ...]
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urlencode

from .base import safe_filename_segment
from .http_client import get_capped, is_saved_web_page, is_web_page, make_session, refuse_web_page
from .parliament_qa_api import date_in_range
from .runlog import RunLog

LS_DEBATE_API = "https://sansad.in/api_ls/debate/text-of-debate"
LS_SESSION_DATES_API = "https://sansad.in/api_ls/business/AllLoksabhaAndSessionDates"
SESSION_DATES_API = LS_SESSION_DATES_API
RS_DEBATE_API = "https://rsdoc.nic.in/business/BusinessVerbatim"
RS_OFFICIAL_API = "https://sansad.in/api_rs/debate/date-wise-debate"
RS_SESSION_DATES_API = "https://sansad.in/api_rs/business/sessionDates"

HEADERS = {
    "Accept": "application/json",
    "User-Agent": "commoner-probe/0.5.0 (github.com/CommonerLLP/commoner-probe; public-interest research; rate-limited)",
    "Referer": "https://sansad.in/ls/debates/text-of-debates",
}

# rsdoc.nic.in/cms.rajyasabha.nic.in returns 406 Not Acceptable for PDF
# requests sent with Accept: application/json (verified live 2026-07-08);
# the LS PDF host (sansad.in/getFile/dms/fetch) does not enforce this, but
# the binary download must not reuse the JSON-API Accept header regardless.
PDF_HEADERS = {k: v for k, v in HEADERS.items() if k != "Accept"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ddmmyyyy_parts(value: str) -> tuple[int, int, int]:
    d, m, y = (int(x) for x in value.strip().split("/"))
    return y, m, d


def date_to_iso(value: str) -> str:
    """'28/01/2026' (DD/MM/YYYY, from the catalog) -> '2026-01-28'."""
    y, m, d = _ddmmyyyy_parts(value)
    return f"{y:04d}-{m:02d}-{d:02d}"


def date_to_mdy(value: str) -> str:
    """'28/01/2026' -> '1/28/2026' (M/D/YYYY, what the debate API expects)."""
    y, m, d = _ddmmyyyy_parts(value)
    return f"{m}/{d}/{y}"


class DebateProbe:
    """Acquire per-day debate-transcript PDFs (topic-less)."""

    def __init__(
        self,
        out_dir: Path,
        *,
        sleep: float = 0.5,
        loksabhas: list[int] | None = None,
        sessions: list[int] | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        house: str = "ls",
        api_url: str = LS_DEBATE_API,
        sessions_api: str = LS_SESSION_DATES_API,
        rs_api_url: str = RS_DEBATE_API,
        rs_sessions_api: str = RS_SESSION_DATES_API,
        rs_official: bool = False,
    ) -> None:
        """*rs_official* reads the Rajya Sabha's official debates, 1952 onwards, in
        place of the verbatim text, which has nothing for the early sessions."""
        self.out_dir = out_dir
        self.sleep = sleep
        self.loksabhas = loksabhas or [18]
        self.sessions = set(sessions) if sessions else None
        self.from_date = from_date
        self.to_date = to_date
        if house not in {"ls", "rs", "both"}:
            raise ValueError("house must be one of: ls, rs, both")
        self.house = house
        self.api_url = api_url
        self.sessions_api = sessions_api
        self.rs_api_url = rs_api_url
        self.rs_sessions_api = rs_sessions_api
        self.rs_official = rs_official
        self.manifest = out_dir / "manifest.jsonl"
        self.pdf_dir = out_dir / "pdfs" / "debates"
        self.session = make_session()
        self.runlog = RunLog(out_dir)

    #: Statuses that never need re-processing. Everything else
    #: ("metadata_only", "download_error") is retryable on a later
    #: downloads-enabled run — the resume-staleness bug class fixed in
    #: indiacode (2026-07-03) and dspace (2026-07-08).
    _TERMINAL_STATUSES = frozenset({"downloaded"})

    def load_seen(self) -> dict[str, str]:
        """Map manifest key -> effective fetch_status (last row wins).

        Legacy rows carry ``fetch_status: "ok"`` whether or not a PDF was
        downloaded — those map to "downloaded"/"metadata_only" by
        ``pdf_path`` presence so old corpora resume correctly.
        """
        seen: dict[str, str] = {}
        if not self.manifest.exists():
            return seen
        with self.manifest.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                key = rec.get("key")
                if not key:
                    continue
                status = rec.get("fetch_status") or ""
                if status == "ok":
                    status = "downloaded" if rec.get("pdf_path") else "metadata_only"
                if rec.get("pdf_path") and is_saved_web_page(self.out_dir / rec["pdf_path"]):
                    status = "download_error"
                seen[key] = status
        return seen

    def append_manifest(self, record: dict) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with self.manifest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def session_catalog(self) -> list[dict]:
        r = self.session.get(self.sessions_api, headers=HEADERS, timeout=45)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else []

    def rs_session_catalog(self) -> list[dict]:
        r = self.session.get(self.rs_sessions_api, headers=HEADERS, timeout=45)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else []

    def iter_sitting_dates(self, catalog: list[dict], loksabha: int) -> Iterator[tuple[int, str]]:
        """Yield (session_no, date_ddmmyyyy) for a Lok Sabha, honouring the
        session filter and from/to date range."""
        entry = next((e for e in catalog if e.get("loksabha") == loksabha), None)
        if not entry:
            return
        for sess in entry.get("sessions", []):
            sno = sess.get("sessionNo")
            if self.sessions and sno not in self.sessions:
                continue
            for raw_date in sess.get("dates", []):
                try:
                    iso = date_to_iso(raw_date)
                except (ValueError, AttributeError):
                    continue
                if not date_in_range(iso, self.from_date, self.to_date):
                    continue
                yield sno, raw_date

    def debate_pdf_url(self, loksabha: int, session_no: int, date_mdy: str) -> str | None:
        params = {
            "loksabha": loksabha,
            "sessionNo": session_no,
            "debateDate": date_mdy,
            "locale": "en",
        }
        url = f"{self.api_url}?{urlencode(params)}"
        r = self.session.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        data = r.json()
        return (data or {}).get("pdfUrl") or None

    def rs_debate_pdfs(self, session_no: int, date_ddmmyyyy: str) -> list[dict]:
        params = {"ses_no": session_no, "ses_dt": date_ddmmyyyy}
        url = f"{self.rs_api_url}?{urlencode(params)}"
        r = self.session.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else []
        pdfs = [row for row in rows if row.get("FileUrl")]
        full_day = [
            row for row in pdfs
            if "full day" in str(row.get("Time") or row.get("Name") or "").lower()
        ]
        return full_day or pdfs

    def rs_official_debates(self, session_no: int) -> dict[str, list[dict]]:
        """``{date: [{"Name", "FileUrl"}]}`` for one session, oldest date first.

        ``Name`` is the version: Floor (as spoken), Hindi, English, or Part-1
        Questions and Answers. The rows have the shape of ``rs_debate_pdfs``.
        """
        r = self.session.get(f"{RS_OFFICIAL_API}?{urlencode({'sessionNo': session_no})}",
                             headers=HEADERS, timeout=60)
        r.raise_for_status()
        days: dict[str, list[dict]] = {}
        for day in r.json():
            files = days.setdefault(date_to_iso(day["date"]), [])
            for file in day.get("fileDetail") or []:
                # The site publishes some addresses with a literal space.
                url = (file.get("fileUrl") or "").strip().replace(" ", "%20")
                if not url or any(f["FileUrl"] == url for f in files):
                    continue
                same = sum(f["version"] == file["fileVersion"] for f in files)
                name = file["fileVersion"] + (f" {same + 1}" if same else "")
                files.append({"Name": name, "FileUrl": url, "version": file["fileVersion"]})
        return dict(sorted(days.items()))

    def _iter_rs_days(self, catalog: list[dict]) -> Iterator[tuple[int, str, Callable[[], list[dict]]]]:
        """``(session, date, look-up)``. The look-up returns the files of that day."""
        if not self.rs_official:
            for session_no, raw_date in self._iter_rs_sitting_dates(catalog):
                yield (session_no, date_to_iso(raw_date),
                       lambda s=session_no, d=raw_date: self.rs_debate_pdfs(s, d))
            return
        for number in sorted(int(entry["session"]) for entry in catalog):
            if self.sessions and number not in self.sessions:
                continue
            try:
                days = self.rs_official_debates(number)
            except Exception as exc:  # noqa: BLE001 - one session must not stop the run
                self.runlog.record_error(f"rs:{number}", exc)
                continue
            for date_iso, files in days.items():
                if date_in_range(date_iso, self.from_date, self.to_date):
                    yield number, date_iso, lambda files=files: files

    def _ls_record(
        self,
        loksabha: int,
        session_no: int,
        date_iso: str,
        *,
        pdf_url: str | None,
        status: str,
        run_id: str,
    ) -> dict:
        now = _now_iso()
        return {
            "key": f"DEBATE|{loksabha}|{session_no}|{date_iso}",
            "run_id": run_id,
            "kind": "floor_debate",
            "record_type": "floor_debate",
            "source": "sansad.in/api_ls/debate/text-of-debate",
            "house": "Lok Sabha",
            "loksabha": loksabha,
            "session_no": session_no,
            "date": date_iso,
            "pdf_url": pdf_url,
            "pdf_path": None,
            "sha256": None,
            "fetch_status": status,
            "fetched_at": now,
            "probed_at": now,
        }

    def _rs_record(
        self,
        session_no: int,
        date_iso: str,
        *,
        pdf_url: str | None,
        status: str,
        run_id: str,
        segment: str | None = None,
    ) -> dict:
        now = _now_iso()
        suffix = f"|{safe_filename_segment(segment)}" if segment else ""
        return {
            "key": f"DEBATE|RS|{session_no}|{date_iso}{suffix}",
            "run_id": run_id,
            "kind": "floor_debate",
            "record_type": "floor_debate",
            "source": RS_OFFICIAL_API.removeprefix("https://") if self.rs_official
            else "rsdoc.nic.in/business/BusinessVerbatim",
            "house": "Rajya Sabha",
            "loksabha": None,
            "session_no": session_no,
            "date": date_iso,
            "segment": segment,
            "pdf_url": pdf_url,
            "pdf_path": None,
            "sha256": None,
            "fetch_status": status,
            "fetched_at": now,
            "probed_at": now,
        }

    def _download_pdf(self, url: str, dest: Path) -> tuple[str | None, str | None]:
        """Download the transcript PDF. Returns (rel_path, sha256) or (None, None)."""
        if (dest.exists() and dest.stat().st_size > 1000
                and not is_web_page(body := dest.read_bytes())):
            return str(dest.relative_to(self.out_dir)), hashlib.sha256(body).hexdigest()
        try:
            body = get_capped(self.session, url, headers=PDF_HEADERS, timeout=120)
            refuse_web_page(body, url)
        except Exception as exc:  # noqa: BLE001
            self.runlog.record_error(f"download:{url}", exc)
            return None, None
        if not body:
            return None, None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return str(dest.relative_to(self.out_dir)), hashlib.sha256(body).hexdigest()

    def _iter_rs_sitting_dates(self, catalog: list[dict]) -> Iterator[tuple[int, str]]:
        for entry in catalog:
            session_no = entry.get("session")
            if self.sessions and session_no not in self.sessions:
                continue
            for raw_date in entry.get("sittingDates", []):
                try:
                    iso = date_to_iso(raw_date)
                except (ValueError, AttributeError):
                    continue
                if not date_in_range(iso, self.from_date, self.to_date):
                    continue
                yield session_no, raw_date

    def _start_run(self, *, dry_run: bool) -> str:
        return self.runlog.start(
            kind="floor_debate",
            scope={
                "house": self.house,
                "loksabhas": self.loksabhas,
                "sessions": sorted(self.sessions) if self.sessions else None,
                "rs_official": self.rs_official,
                "from_date": self.from_date,
                "to_date": self.to_date,
                "dry_run": dry_run,
            },
            topic_name="",
            topic_path=None,
            classifier_mode="",
            classifier_config={},
        )

    def probe(self, *, max_records: int | None = None, download: bool = False, dry_run: bool = False) -> list[dict]:
        seen = self.load_seen()
        run_id = self._start_run(dry_run=dry_run)
        out: list[dict] = []
        added = 0
        if self.house in {"ls", "both"}:
            try:
                catalog = self.session_catalog()
            except Exception as exc:  # noqa: BLE001
                self.runlog.record_error("ls_session_catalog", exc)
                out.append({
                    "key": "DEBATE|LS|_catalog|_fetch_error",
                    "run_id": run_id,
                    "kind": "floor_debate",
                    "record_type": "floor_debate",
                    "source": "sansad.in/api_ls/business/AllLoksabhaAndSessionDates",
                    "house": "Lok Sabha",
                    "fetch_status": "fetch_error",
                    "error": str(exc)[:500],
                    "probed_at": _now_iso(),
                })
            else:
                for loksabha in self.loksabhas:
                    for session_no, raw_date in self.iter_sitting_dates(catalog, loksabha):
                        date_iso = date_to_iso(raw_date)
                        key = f"DEBATE|{loksabha}|{session_no}|{date_iso}"
                        prior = seen.get(key)
                        if prior in self._TERMINAL_STATUSES or (prior is not None and not download):
                            continue
                        if dry_run:
                            out.append(self._ls_record(
                                loksabha, session_no, date_iso, pdf_url=None, status="dry_run", run_id=run_id
                            ))
                            seen[key] = "dry_run"
                            continue
                        try:
                            pdf_url = self.debate_pdf_url(loksabha, session_no, date_to_mdy(raw_date))
                        except Exception as exc:  # noqa: BLE001
                            self.runlog.record_error(f"ls:{loksabha}:{session_no}:{date_iso}", exc)
                            continue
                        if not pdf_url:
                            continue
                        if download:
                            fname = f"ls{loksabha}_s{session_no}_{safe_filename_segment(date_iso)}.pdf"
                            rel, sha = self._download_pdf(pdf_url, self.pdf_dir / fname)
                            status = "downloaded" if rel else "download_error"
                            rec = self._ls_record(loksabha, session_no, date_iso, pdf_url=pdf_url, status=status, run_id=run_id)
                            rec["pdf_path"], rec["sha256"] = rel, sha
                        else:
                            rec = self._ls_record(loksabha, session_no, date_iso, pdf_url=pdf_url, status="metadata_only", run_id=run_id)
                        self.append_manifest(rec)
                        seen[key] = rec["fetch_status"]
                        out.append(rec)
                        added += 1
                        if max_records is not None and added >= max_records:
                            break
                        if self.sleep:
                            time.sleep(self.sleep)
                    if max_records is not None and added >= max_records:
                        break

        if self.house in {"rs", "both"} and (max_records is None or added < max_records):
            try:
                rs_catalog = self.rs_session_catalog()
            except Exception as exc:  # noqa: BLE001
                self.runlog.record_error("rs_session_catalog", exc)
                out.append({
                    "key": "DEBATE|RS|_catalog|_fetch_error",
                    "run_id": run_id,
                    "kind": "floor_debate",
                    "record_type": "floor_debate",
                    "source": "sansad.in/api_rs/business/sessionDates",
                    "house": "Rajya Sabha",
                    "fetch_status": "fetch_error",
                    "error": str(exc)[:500],
                    "probed_at": _now_iso(),
                })
            else:
                for session_no, date_iso, look_up in self._iter_rs_days(rs_catalog):
                    key_prefix = f"DEBATE|RS|{session_no}|{date_iso}"
                    if dry_run:
                        key = key_prefix
                        prior = seen.get(key)
                        if prior in self._TERMINAL_STATUSES or (prior is not None and not download):
                            continue
                        out.append(self._rs_record(session_no, date_iso, pdf_url=None, status="dry_run", run_id=run_id))
                        seen[key] = "dry_run"
                        continue
                    try:
                        pdfs = look_up()
                    except Exception as exc:  # noqa: BLE001
                        self.runlog.record_error(f"rs:{session_no}:{date_iso}", exc)
                        continue
                    for row in pdfs:
                        segment = str(row.get("Time") or row.get("Name") or "").strip() or None
                        key = key_prefix + (f"|{safe_filename_segment(segment)}" if segment else "")
                        prior = seen.get(key)
                        if prior in self._TERMINAL_STATUSES or (prior is not None and not download):
                            continue
                        pdf_url = row.get("FileUrl")
                        if download and pdf_url:
                            suffix = safe_filename_segment(segment or "full-day")
                            fname = f"rs_s{session_no}_{safe_filename_segment(date_iso)}_{suffix}.pdf"
                            rel, sha = self._download_pdf(pdf_url, self.pdf_dir / fname)
                            status = "downloaded" if rel else "download_error"
                            rec = self._rs_record(
                                session_no, date_iso, pdf_url=pdf_url, status=status, run_id=run_id, segment=segment,
                            )
                            rec["pdf_path"], rec["sha256"] = rel, sha
                        else:
                            rec = self._rs_record(
                                session_no, date_iso, pdf_url=pdf_url, status="metadata_only", run_id=run_id, segment=segment,
                            )
                        self.append_manifest(rec)
                        seen[key] = rec["fetch_status"]
                        out.append(rec)
                        added += 1
                        if max_records is not None and added >= max_records:
                            break
                        if self.sleep:
                            time.sleep(self.sleep)
                    if max_records is not None and added >= max_records:
                        break
        self.runlog.finish(added=added)
        return out
