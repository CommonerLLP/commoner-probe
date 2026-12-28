# SPDX-License-Identifier: MIT
"""Acquire parliamentary questions and answers from the sansad.in JSON APIs.

CONTEXT
=======
The Lok Sabha and Rajya Sabha Secretariats operate the sources.
The hosts are sansad.in and rsdoc.nic.in.
Each House serves a different contract.
The Rajya Sabha API takes a whereclause. It echoes the member code.
The Lok Sabha question list carries member names. It carries no member code.
Each Lok Sabha row links one PDF.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Iterator

if TYPE_CHECKING:
    from .members import MPRoster
from urllib.parse import urlencode

from .base import BaseProbe, _private_tmp_path, now, safe_filename_segment
from .http_client import iter_capped
from .qno_guard import MISMATCH, UNREADABLE, VERIFIED, check_question_number
from .textparse import PdfTextUnavailable, extract_pdf_text
from .topics import TopicProfile

LS_API_BASE = "https://elibrary.sansad.in/server/api"
RS_API_SEARCH = "https://rsdoc.nic.in/Question/Search_Questions"
LS_CATEGORY_QA = "Part 1(Questions And Answers)"

# sansad.in portal (Next.js + api_ls) surfaces, live-verified 2026-07-17
# recon 2026-07-17:
# * qetAllQuestions — the LS question list. `sessionNumber` is the honored
#   session param; `sessionNo` is silently IGNORED (falls back to the
#   latest session). Rows carry member NAMES (array), no mpCode.
# * AllLoksabhaAndSessionDates — session calendar per Lok Sabha.
# * member/member-list — roster with stable mpCode + lastLoksabha.
# The portal's member-filtered question endpoints (qetFilteredQuestionsAns
# et al., seen in the site's JS registry) resisted systematic param
# probing — do NOT build on them until a browser capture verifies the
# call shape.
LS_PORTAL_QUESTION_LIST_API = "https://sansad.in/api_ls/question/qetAllQuestions"
LS_PORTAL_SESSIONS_API = "https://sansad.in/api_ls/business/AllLoksabhaAndSessionDates"
LS_PORTAL_ROSTER_API = "https://sansad.in/api_ls/member/member-list"
RS_PORTAL_ROSTER_API = "https://sansad.in/api_rs/member/member-list"
LS_PORTAL_SOURCE = "sansad.in/api_ls/question"

RS_PORTAL_SESSIONS_API = "https://sansad.in/api_rs/business/sessionDates"


def _portal_date_iso(value: str | None) -> str:
    """'dd/mm/yyyy' -> ISO. Both session calendars use this form."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%d/%m/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _halve_to_multiple(size: int, unit: int) -> int:
    """Half of `size`, snapped down to a multiple of `unit` and never below it.

    Page sizes must stay multiples of the floor so that every offset the walk
    produces is also a multiple of it. Plain integer halving breaks that —
    500 -> 250 -> 125 -> 62 -> 31 leaves offsets like 558 that no coarser page
    boundary lands on, which is what stopped a degraded walk from ever
    recovering its page size.
    """
    return max(unit, (max(size // 2, unit) // unit) * unit)


@dataclass(frozen=True)
class SessionEntry:
    """One session of one House, in a shape that does not depend on the House.

    `loksabha` is None for the Rajya Sabha, which is permanent and numbers its
    sessions continuously since 1952. For the Lok Sabha it is required, because
    session numbers restart each term: 18/8 and 17/8 are different sessions.
    """

    house: str            # "ls" | "rs"
    loksabha: int | None
    session: int
    periods: list[str]    # LS only; a list, because a session can be split
    sitting_dates: list[str]

    @property
    def first_sitting(self) -> str:
        return self.sitting_dates[0] if self.sitting_dates else ""

    @property
    def last_sitting(self) -> str:
        return self.sitting_dates[-1] if self.sitting_dates else ""

    @property
    def sittings(self) -> int:
        return len(self.sitting_dates)

    def as_dict(self) -> dict:
        return {
            "house": self.house,
            "loksabha": self.loksabha,
            "session": self.session,
            "periods": self.periods,
            "sittings": self.sittings,
            "first_sitting": self.first_sitting,
            "last_sitting": self.last_sitting,
            "sitting_dates": self.sitting_dates,
        }

#: Page size for member-less LS session enumeration. Live-verified 2026-08-14
#: against lkNo 18 session 8: sizes 100/500/1000 are all honoured, and 1000
#: returns a whole session in five requests (1000/1000/1000/1000/500, then
#: empty) for 4,500 records. There is no per-session cap.
#: The per-member path keeps the 100 default, where paging is not the cost.
#:
#: `totalRecordSize` IS the session total, and a note here said the opposite —
#: that it echoes the page size — until it was measured. Re-measured live
#: 2026-08-17: session 8 declares 4,500 at pageSize 1, 100 and 1000, on page 1
#: and page 2 alike; lkNo 13 session 8 declares 5,082 and session 9 declares
#: 8,628. So it reconciles a read, and `paginate_ls_question_list` uses it.
LS_PORTAL_PAGE_SIZE = 1000

HEADERS = {
    "Accept": "application/json",
    "User-Agent": "commoner-probe/0.5.0 (+https://github.com/CommonerLLP/commoner-probe; public-interest research; rate-limited)",
}
RS_HEADERS = {
    **HEADERS,
    "Origin": "https://sansad.in",
    "Referer": "https://sansad.in/",
}
# Binary PDF fetches must not carry the JSON Accept header (the
# latent-406 class) — same pattern as debates.py's PDF_HEADERS.
PDF_HEADERS = {k: v for k, v in HEADERS.items() if k != "Accept"}




def stable_key(house: str, qtype: str | None, qno: str | None, date: str | None) -> str:
    h = "LS" if house.lower().startswith("lok") else "RS"
    qt = (qtype or "U").strip().upper()[:1] or "U"
    qn = str(qno or "X").strip().split(".")[0]
    return f"{h}|{qt}|{qn}|{(date or '')[:10]}"


def date_in_range(value: str | None, from_date: str | None, to_date: str | None) -> bool:
    if not value:
        return True
    d = value[:10]
    return not ((from_date and d < from_date) or (to_date and d > to_date))


def md_value(metadata: dict, key: str, default: str = "") -> str:
    arr = metadata.get(key) or []
    if arr and isinstance(arr, list) and isinstance(arr[0], dict):
        return arr[0].get("value", default)
    return default


def md_values(metadata: dict, key: str) -> list[str]:
    arr = metadata.get(key) or []
    return [v.get("value", "") for v in arr if isinstance(v, dict) and v.get("value")]


def rs_date_iso(value: str | None) -> str:
    if not value:
        return ""
    try:
        return datetime.strptime(value.strip()[:10], "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        return value[:10]


def month_windows(from_date: str, to_date: str) -> list[tuple[str, str]]:
    """Split an ISO date range into calendar-month-clipped (start, end) windows."""
    start = datetime.strptime(from_date[:10], "%Y-%m-%d").date()
    end = datetime.strptime(to_date[:10], "%Y-%m-%d").date()
    windows: list[tuple[str, str]] = []
    cur = start
    while cur <= end:
        if cur.month == 12:
            nxt = cur.replace(year=cur.year + 1, month=1, day=1)
        else:
            nxt = cur.replace(month=cur.month + 1, day=1)
        windows.append((cur.isoformat(), min(end, nxt - timedelta(days=1)).isoformat()))
        cur = nxt
    return windows


def geo_fence_hint(exc: Exception, host: str = "elibrary.sansad.in") -> str | None:
    """Return a human-readable geo-fence explanation for *exc*, or None.

    sansad.in / elibrary.sansad.in are geo-fenced at the DNS level: from
    non-India egress the hostnames return NXDOMAIN. That surfaces either as
    a resolution error, or — because ``url_safety.is_safe_url`` also calls
    ``getaddrinfo`` — as a misleading "rejected by SSRF guard" ValueError.
    """
    text = f"{type(exc).__name__}: {exc}".lower()
    dns_markers = (
        "getaddrinfo",
        "name or service not known",
        "nodename nor servname",
        "nameresolution",
        "temporary failure in name resolution",
    )
    hint = (
        f"{host} unreachable ({type(exc).__name__}: {exc}). "
        "The Parliament Digital Library is geo-fenced to India at the DNS "
        "level; run this command from an India-egress host."
    )
    if any(m in text for m in dns_markers):
        return hint
    if "ssrf guard" in text:
        try:
            socket.getaddrinfo(host, None)
        except socket.gaierror:
            return hint
    return None


class SansadProbe(BaseProbe):
    def __init__(
        self,
        topic: TopicProfile | None,
        out_dir: Path,
        *,
        sleep: float = 0.25,
        topic_path: Path | str | None = None,
        resolver=None,
        member_name: str | None = None,
        enumerate_all: bool = False,
        mp_code: int | None = None,
    ):
        if member_name and mp_code is not None:
            raise ValueError("member_name and mp_code are mutually exclusive")
        # Allow missing topic if member_name or mp_code is given
        if topic is None:
            # We mock a minimal topic profile for the BaseProbe init
            from .topics import TopicProfile
            name = "full-enumeration" if enumerate_all else "member-driven"
            topic = TopicProfile(name=name, description="", search_groups=[], lok_sabha_ministries=[], rajya_sabha_ministry_likes=[])
        super().__init__(
            topic,
            out_dir,
            sleep=sleep,
            topic_path=topic_path,
            resolver=resolver,
        )
        self.member_name = member_name
        self.mp_code = mp_code
        self.enumerate_all = enumerate_all
        self.windows_path = out_dir / "_windows.jsonl"
        self._roster: MPRoster | None = None
        #: Answers whose document printed a different question number than the
        #: one requested. Reported in the run log so a consumer reads the rate
        #: off the run rather than inferring it.
        self.qno_mismatches = 0
        #: Every guard verdict, by status. The mismatch count alone cannot say
        #: whether a slice was READ at all: one consumer run returned 25 of 25
        #: `unreadable` on a layout the guard does not support, and zero
        #: mismatches described that run exactly as it describes a clean one.
        self.qno_status_counts: Counter[str] = Counter()
        #: The counts as of the last bucket recorded, so each bucket reports
        #: its own verdicts rather than the run's running total.
        self._qno_status_mark: Counter[str] = Counter()
        if self.member_name:
            self.log(
                "WARNING: --member uses name-prefix matching, which is identity-UNSAFE "
                "where names collide across members/terms. Prefer --mp-code."
            )

    @property
    def roster(self):
        """Lazy-loaded MP roster for enrichment."""
        if self._roster is None:
            from .members import MPRoster

            self._roster = MPRoster(self.session)
            self.log("Fetching MP rosters (LS + RS)...")
            try:
                self._roster.load_ls()
                self._roster.load_rs()
            except Exception as e:
                self.log(f"Warning: Failed to load MP rosters: {e}")
        return self._roster

    def _enrich_askers(self, rec: dict) -> None:
        """Add party/house details (v0.4.0) and stable entity_ids (v0.5.0).

        ``asker_details`` carries party/party_name/house from the in-memory
        MPRoster — backwards-compatible with v0.4.0 consumers.
        ``asker_entity_ids`` is the v0.5.0 schema commitment: a parallel list
        same length as ``askers``, with stable entity_ids when the resolver
        could match confidently and ``None`` otherwise. Always present on
        every QA record so consumers can rely on its shape regardless of
        whether ``--with-entities`` was used.
        """
        askers = rec.get("askers") or []
        details = []
        entity_ids = []
        for name in askers:
            info = self.roster.lookup(name)
            ctx = None
            if info:
                ctx = {
                    "name": info.name,
                    "party": info.party,
                    "party_name": info.party_name,
                    "house": info.house,
                    "state": info.state,
                }
                details.append(ctx)
            else:
                details.append({"name": name, "party": None})

            if self.resolver:
                result = self.resolver.resolve(name, context=ctx, kind_hint="mp")
                entity_ids.append(result.entity_id if result.status == "resolved" else None)
            else:
                entity_ids.append(None)

        rec["asker_details"] = details
        rec["asker_entity_ids"] = entity_ids
        rec.setdefault("responder_entity_id", None)
        rec.setdefault("responder_role_at_event", None)

    def ls_search_page(
        self,
        query: str,
        ministry: str,
        page: int,
        size: int = 100,
        date_range: tuple[str, str] | None = None,
    ) -> dict:
        params = [
            ("query", query),
            ("dsoType", "item"),
            ("page", str(page)),
            ("size", str(size)),
            ("f.category", f"{LS_CATEGORY_QA},equals"),
        ]
        if ministry:
            params.append(("f.ministry", f"{ministry},equals"))
        if date_range:
            # Live-verified 2026-07-08: the eLibrary DSpace instance exposes a
            # `dateIssued` range facet ([YYYY-MM-DD TO YYYY-MM-DD] filters to
            # exact days) and a `dc.date.issued` sort option. The explicit sort
            # keeps empty-query pagination stable — Solr's default score sort
            # is constant (hence unordered) when there is no query text.
            params.append(("f.dateIssued", f"[{date_range[0]} TO {date_range[1]}],equals"))
            params.append(("sort", "dc.date.issued,ASC"))
        url = f"{LS_API_BASE}/discover/search/objects?" + urlencode(params)
        r = self.session.get(url, headers=HEADERS, timeout=45)
        r.raise_for_status()
        return r.json()

    def ls_search_all(
        self,
        query: str,
        ministry: str,
        limit: int | None,
        date_range: tuple[str, str] | None = None,
    ) -> Iterator[dict]:
        page = 0
        yielded = 0
        while True:
            data = self.ls_search_page(query, ministry, page=page, date_range=date_range)
            result = data.get("_embedded", {}).get("searchResult", {})
            objects = result.get("_embedded", {}).get("objects", [])
            if not objects:
                return
            for obj in objects:
                item = obj.get("_embedded", {}).get("indexableObject")
                if not item:
                    continue
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            meta = result.get("page", {})
            if page + 1 >= meta.get("totalPages", 0):
                return
            page += 1
            time.sleep(self.sleep)

    def ls_pdf_url(self, item_uuid: str) -> str | None:
        r = self.session.get(f"{LS_API_BASE}/core/items/{item_uuid}/bundles", headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return None
        bundles = r.json().get("_embedded", {}).get("bundles", [])
        original = next((b for b in bundles if b.get("name") == "ORIGINAL"), None)
        if not original:
            return None
        bitstreams_url = original.get("_links", {}).get("bitstreams", {}).get("href")
        if not bitstreams_url:
            return None
        r2 = self.session.get(bitstreams_url, headers=HEADERS, timeout=30)
        if r2.status_code != 200:
            return None
        bitstreams = r2.json().get("_embedded", {}).get("bitstreams", [])
        pdf = next((b for b in bitstreams if (b.get("name") or "").lower().endswith(".pdf")), None)
        return pdf.get("_links", {}).get("content", {}).get("href") if pdf else None

    def write_pdf(self, url: str, path: Path, headers: dict) -> bool:
        """As ``BaseProbe.write_pdf``: temp file, then rename.

        Overridden for the longer timeout and the DSpace 200-only check, not
        to change the write guarantee — an interrupted download here left the
        same permanently-accepted truncated PDF.
        """
        if path.exists() and path.stat().st_size > 1000:
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        r = self.session.get(url, headers=headers, timeout=120, stream=True)
        if r.status_code != 200:
            return False
        tmp_path = _private_tmp_path(path)
        try:
            with tmp_path.open("wb") as f:
                for chunk in iter_capped(r):
                    f.write(chunk)
            if tmp_path.stat().st_size <= 1000:
                return False
            os.replace(tmp_path, path)
            return True
        finally:
            tmp_path.unlink(missing_ok=True)

    def _ls_record(self, item: dict, *, run_id: str, group: str, query: str, ministry: str) -> dict:
        md = item.get("metadata", {})
        date = md_value(md, "dc.date.issued")
        qtype = md_value(md, "dc.identifier.questiontype")
        qno = md_value(md, "dc.identifier.questionnumber")
        return {
            "key": stable_key("Lok Sabha", qtype, qno, date),
            "run_id": run_id,
            "kind": "qa",
            "house": "Lok Sabha",
            "uuid": item.get("uuid"),
            "handle": item.get("handle"),
            "title": md_value(md, "dc.title"),
            "date": date,
            "qtype": qtype,
            "qno": qno,
            "session": md_value(md, "dc.identifier.sessionnumber"),
            "loksabhanumber": md_value(md, "dc.identifier.loksabhanumber"),
            "ministry": md_value(md, "dc.relation.ministry") or ministry,
            "askers": md_values(md, "dc.contributor.members"),
            "uri": md_value(md, "dc.identifier.uri"),
            "source": "elibrary.sansad.in",
            "found_via_group": group,
            "found_via_query": query,
            "probed_at": now(),
        }

    def verify_document_qno(self, rec: dict, *, pdf_path: Path | None = None) -> None:
        """Stamp `rec` with the question number its own answer prints.

        sansad.in serves 2594's document at the AU2549 URL, live and
        reproducibly, so the requested number and the document disagree and
        nothing downstream can tell. The same misassignment reaches
        the inline `answerText`, where there is no PDF to read.

        The document is kept whatever the verdict. It is a real government
        reply and belongs to SOME question; a suppressed download is harder to
        notice than a flagged one.

        Page one only, and never more than the header needs. An unreadable
        document is recorded as unreadable, never as a mismatch — 4.7% of
        probe-fetched LS answers print no number of their own.
        """
        if pdf_path is not None:
            try:
                text = extract_pdf_text(pdf_path, last_page=1)
            except (PdfTextUnavailable, OSError):
                # No backend, or the file went away. Neither says anything
                # about the document's number, so neither may read as a
                # verdict on it.
                rec["document_qno"], rec["document_qno_status"] = None, UNREADABLE
                self.qno_status_counts[UNREADABLE] += 1
                return
        else:
            text = rec.get("answer_text") or ""
        printed, status = check_question_number(rec.get("qno"), text)
        rec["document_qno"], rec["document_qno_status"] = printed, status
        self.qno_status_counts[status] += 1
        if status == MISMATCH:
            self.qno_mismatches += 1
            self.log(
                f"WARNING: {rec.get('key')} was fetched as question {rec.get('qno')} "
                f"and its answer prints QUESTION NO. {printed}. The document is KEPT "
                "and flagged; re-fetching cannot repair a source-side swap."
            )

    def _record_bucket(self, **fields) -> None:
        """`RunLog.record_bucket` plus this bucket's guard verdicts by status.

        Every QA bucket goes through here, so no crawl path can ship without
        the counts. Adding the delta at each call site instead put it on one
        path of five, and the reported case ran on a different one.

        `qno_status` is one field holding three numbers rather than three
        fields. `qno_mismatches` already means the mismatch count and keeps
        that meaning for the consumers reading it.
        """
        delta = {status: self.qno_status_counts[status] - self._qno_status_mark[status]
                 for status in (VERIFIED, MISMATCH, UNREADABLE)}
        self._qno_status_mark = Counter(self.qno_status_counts)
        self.runlog.record_bucket(qno_status=delta, **fields)

    def _ls_attach_pdf(self, rec: dict) -> None:
        pdf_url = self.ls_pdf_url(rec["uuid"])
        if not pdf_url:
            return
        qtype_seg = safe_filename_segment((rec["qtype"] or "U").upper()[:1])
        qno_seg = safe_filename_segment(rec["qno"] or "X")
        uuid_seg = safe_filename_segment(rec["uuid"][:8].replace("-", ""))
        fname = f"{qtype_seg}{qno_seg}_{uuid_seg}.pdf"
        pdf_path = self.pdf_dir / "ls" / fname
        if self.write_pdf(pdf_url, pdf_path, HEADERS):
            rec["pdf_url"] = pdf_url
            rec["pdf_path"] = str(pdf_path.relative_to(self.out_dir))
            self.verify_document_qno(rec, pdf_path=pdf_path)

    def _rs_record(self, row: dict, *, run_id: str, found_via: str) -> dict:
        date = rs_date_iso(row.get("ans_date"))
        qtype = (row.get("qtype") or "").strip()
        qno = str(row.get("qno") or "").split(".")[0]
        return {
            "key": stable_key("Rajya Sabha", qtype, qno, date),
            "run_id": run_id,
            "kind": "qa",
            "house": "Rajya Sabha",
            "qslno": row.get("qslno"),
            "ses_no": row.get("ses_no"),
            "title": (row.get("qtitle") or "").strip(),
            "date": date,
            "qtype": qtype,
            "qno": qno,
            "ministry": (row.get("min_name") or "").strip(),
            "askers": [row.get("name")] if row.get("name") else [],
            "question_text": row.get("qn_text"),
            "answer_text": row.get("ans_text"),
            "pdf_url": row.get("files"),
            "pdf_url_hindi": row.get("hindifiles"),
            "mp_code": row.get("mp_code"),
            "source": "rsdoc.nic.in",
            "found_via_query": found_via,
            "status": (row.get("status") or "").strip(),
            "probed_at": now(),
        }

    def _rs_attach_pdf(self, rec: dict) -> None:
        if not rec.get("pdf_url"):
            return
        qtype_seg = safe_filename_segment((rec["qtype"] or "U").upper()[:1])
        qno_seg = safe_filename_segment(rec["qno"] or "X")
        qslno_seg = safe_filename_segment(rec.get("qslno"))
        fname = f"{qtype_seg}{qno_seg}_{qslno_seg}.pdf"
        pdf_path = self.pdf_dir / "rs" / fname
        if self.write_pdf(rec["pdf_url"], pdf_path, RS_HEADERS):
            rec["pdf_path"] = str(pdf_path.relative_to(self.out_dir))
            self.verify_document_qno(rec, pdf_path=pdf_path)
            return
        # No PDF landed, so the inline answer the RS API served is all there is
        # to check — and inline text carries the same defect.
        self.verify_document_qno(rec)

    def load_window_states(self) -> dict[str, dict]:
        states: dict[str, dict] = {}
        if not self.windows_path.exists():
            return states
        with self.windows_path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("window_id"):
                    states[rec["window_id"]] = rec
        return states

    def record_window(self, rec: dict) -> None:
        self._append_jsonl(self.windows_path, rec)

    def probe_ls(
        self,
        seen: set[str],
        *,
        from_date: str | None,
        to_date: str | None,
        qtype_filter: str | None,
        limit: int | None,
        max_buckets: int | None,
        max_records: int | None,
        download: bool,
    ) -> int:
        run_id = self.runlog.start(
            kind="qa",
            scope={
                "house": "ls",
                "from_date": from_date,
                "to_date": to_date,
                "limit": limit,
                "max_buckets": max_buckets,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        added = 0
        searches = [("member", self.member_name)] if self.member_name else self.topic.searches(max_buckets)
        ministries = [""] if self.member_name else self.topic.lok_sabha_ministries
        for group, query in searches:
            for ministry in ministries:
                self.log(f"LS query={query!r} ministry={ministry}")
                # Per-bucket counters for the audit trail. Surfaced 2026-05-08:
                # empty-result crawls were undebuggable from _runs.jsonl alone.
                bkt_t0 = time.monotonic()
                bkt_raw = bkt_after_date = bkt_kept = bkt_skipped_seen = bkt_no_match = 0
                bkt_error: str | None = None
                try:
                    for item in self.ls_search_all(query, ministry, limit):
                        bkt_raw += 1
                        uuid = item.get("uuid")
                        md = item.get("metadata", {})
                        date = md_value(md, "dc.date.issued")
                        qtype = md_value(md, "dc.identifier.questiontype")
                        qno = md_value(md, "dc.identifier.questionnumber")
                        if qtype_filter and (qtype or "").strip().lower() != qtype_filter:
                            continue
                        key = stable_key("Lok Sabha", qtype, qno, date)
                        if not date_in_range(date, from_date, to_date):
                            continue
                        bkt_after_date += 1
                        if not uuid:
                            continue
                        if key in seen:
                            bkt_skipped_seen += 1
                            continue
                        title = md_value(md, "dc.title")
                        if not self.member_name and self.topic.filter_fn is not None and not self.topic.filter_fn(title, query):
                            bkt_no_match += 1
                            continue
                        rec = self._ls_record(item, run_id=run_id, group=group, query=query, ministry=ministry)
                        if (
                            self.topic.record_filter_fn is not None
                            and not self.topic.record_filter_fn(rec)
                        ):
                            bkt_no_match += 1
                            continue
                        if download:
                            self._ls_attach_pdf(rec)
                        rec.setdefault("language_classified", ["en"])
                        self._enrich_askers(rec)
                        self.append(rec)
                        seen.add(key)
                        added += 1
                        bkt_kept += 1
                        if max_records is not None and added >= max_records:
                            self._record_bucket(
                                kind="ls_qa", group=group, query=query, ministry=ministry,
                                raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                                no_match=bkt_no_match, kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                                elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                                error=None,
                            )
                            self.runlog.finish(added=added)
                            return added
                        time.sleep(self.sleep)
                except Exception as exc:  # noqa: BLE001
                    bkt_error = f"{type(exc).__name__}: {exc}"
                    self.log(f"LS failed query={query!r} ministry={ministry}: {exc}")
                    self.runlog.record_error(where=f"ls/{ministry}/{query}", exc=exc)
                finally:
                    self._record_bucket(
                        kind="ls_qa", group=group, query=query, ministry=ministry,
                        raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                        no_match=bkt_no_match, kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                        elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                        error=bkt_error,
                    )
        self.runlog.finish(added=added)
        return added

    def rs_search_session(self, ses_no: int, ministry_like: str, member_name: str | None = None, mp_code: int | None = None) -> list[dict]:
        if mp_code is not None:
            # Identity-safe member retrieval: rows carry the
            # roster-pinned mp_code, live-verified against the RS roster
            # 2026-07-17 (mpCode 2372 = "Shri Sanjay Singh" both sides).
            where = f"ses_no={ses_no} and mp_code={mp_code}"
        elif member_name:
            where = f"ses_no={ses_no} and name like '{member_name}%'"
            if ministry_like:
                where += f" and min_name like '{ministry_like}%'"
        elif ministry_like:
            where = f"ses_no={ses_no} and min_name like '{ministry_like}%'"
        else:
            # Live-verified 2026-07-08: a bare ses_no whereclause returns the
            # entire session in one response (session 267 = 4,371 rows / 5.3MB),
            # no pagination — the member-less enumeration path.
            where = f"ses_no={ses_no}"
        r = self.session.get(RS_API_SEARCH, params={"whereclause": where}, headers=RS_HEADERS, timeout=60)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, dict):
            return data.get("data", []) or []
        return data if isinstance(data, list) else []

    def probe_rs(
        self,
        seen: set[str],
        *,
        sessions: Iterable[int],
        from_date: str | None,
        to_date: str | None,
        qtype_filter: str | None,
        limit: int | None,
        max_buckets: int | None,
        max_records: int | None,
        download: bool,
    ) -> int:
        sessions_list = list(sessions)
        rs_member_name = None
        if self.mp_code is not None:
            member = self.resolve_rs_member(self.mp_code)
            rs_member_name = (member.get("mpName") or "").strip()
            self.log(f"RS mpCode {self.mp_code} = {rs_member_name!r} (code-pinned whereclause retrieval).")
        run_id = self.runlog.start(
            kind="qa",
            scope={
                "house": "rs",
                "sessions": sessions_list,
                "mp_code": self.mp_code,
                "member": rs_member_name,
                "from_date": from_date,
                "to_date": to_date,
                "limit": limit,
                "max_buckets": max_buckets,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        self.log("RS: keeping all ministry-matched rows (no in-crawler classification).")
        added = 0
        ministries = [""] if (self.member_name or self.mp_code is not None) else self.topic.rajya_sabha_ministry_likes
        if max_buckets is not None:
            ministries = ministries[:max_buckets]
        for ses_no in sessions_list:
            for ministry in ministries:
                self.log(f"RS session={ses_no} ministry_like={ministry}%")
                # Per-bucket counters (audit trail).
                bkt_t0 = time.monotonic()
                bkt_raw = bkt_after_date = bkt_kept = bkt_skipped_seen = bkt_no_match = 0
                bkt_error: str | None = None
                try:
                    records = self.rs_search_session(ses_no, ministry, member_name=self.member_name, mp_code=self.mp_code)
                except Exception as exc:  # noqa: BLE001
                    bkt_error = f"{type(exc).__name__}: {exc}"
                    self.log(f"RS failed session={ses_no} ministry={ministry}: {exc}")
                    self.runlog.record_error(where=f"rs/{ses_no}/{ministry}", exc=exc)
                    self._record_bucket(
                        kind="rs_qa", session=ses_no, ministry=ministry,
                        raw_returned=0, after_date_filter=0, no_match=0,
                        kept=0, skipped_seen=0,  # exception path: counters not yet populated
                        elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                        error=bkt_error,
                    )
                    continue
                kept_for_bucket = 0
                for row in records:
                    bkt_raw += 1
                    if self.mp_code is not None and row.get("mp_code") != self.mp_code:
                        # Drift guard: the API should honour the mp_code
                        # whereclause, but a row for anyone else is dropped
                        # and counted, never silently kept.
                        bkt_no_match += 1
                        continue
                    date = rs_date_iso(row.get("ans_date"))
                    qtype = (row.get("qtype") or "").strip()
                    if qtype_filter and qtype.lower() != qtype_filter:
                        continue
                    qno = str(row.get("qno") or "").split(".")[0]
                    key = stable_key("Rajya Sabha", qtype, qno, date)
                    if not date_in_range(date, from_date, to_date):
                        continue
                    bkt_after_date += 1
                    if key in seen:
                        bkt_skipped_seen += 1
                        continue
                    title = (row.get("qtitle") or "").strip()
                    if self.topic.filter_fn is not None and not self.topic.filter_fn(title, ministry):
                        bkt_no_match += 1
                        continue
                    found_via = f"mp_code:{self.mp_code}" if self.mp_code is not None else ministry
                    rec = self._rs_record(row, run_id=run_id, found_via=found_via)
                    if (
                        self.topic.record_filter_fn is not None
                        and not self.topic.record_filter_fn(rec)
                    ):
                        bkt_no_match += 1
                        continue
                    if download:
                        self._rs_attach_pdf(rec)
                    rec.setdefault("language_classified", ["en"])
                    self._enrich_askers(rec)
                    self.append(rec)
                    seen.add(key)
                    added += 1
                    kept_for_bucket += 1
                    bkt_kept += 1
                    if max_records is not None and added >= max_records:
                        self._record_bucket(
                            kind="rs_qa", session=ses_no, ministry=ministry,
                            raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                            no_match=bkt_no_match, kept=bkt_kept,
                            skipped_seen=bkt_skipped_seen,
                            elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                            error=None,
                        )
                        self.runlog.finish(added=added)
                        return added
                    if limit is not None and kept_for_bucket >= limit:
                        break
                    time.sleep(self.sleep)
                self._record_bucket(
                    kind="rs_qa", session=ses_no, ministry=ministry,
                    raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                    no_match=bkt_no_match, kept=bkt_kept,
                    skipped_seen=bkt_skipped_seen,
                    elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                    error=None,
                )
        self.runlog.finish(added=added)
        return added

    # ---- member-ID retrieval ----

    def resolve_rs_member(self, mp_code: int) -> dict:
        """Exact RS roster row for an mpCode. Raises KeyError when absent.

        Retrieval itself is code-pinned in the rsdoc whereclause; this lookup
        exists so the run log names who the code belongs to before any rows
        are attributed to it.
        """
        r = self.session.get(RS_PORTAL_ROSTER_API, headers=HEADERS, timeout=45)
        r.raise_for_status()
        matches = [m for m in r.json() if int(m.get("mpCode") or 0) == mp_code]
        if not matches:
            raise KeyError(f"no RS roster member with mpCode={mp_code}")
        return matches[0]

    def resolve_ls_member(self, mp_code: int) -> dict:
        """Exact LS roster row for an mpCode. Raises KeyError when absent.

        Also warns when the resolved name is shared by another roster entry —
        the question list carries names, not codes, so an exact-name filter
        cannot distinguish same-named members (documented limitation).
        """
        r = self.session.get(LS_PORTAL_ROSTER_API, headers=HEADERS, timeout=45)
        r.raise_for_status()
        rows = r.json()
        matches = [m for m in rows if int(m.get("mpCode") or 0) == mp_code]
        if not matches:
            raise KeyError(f"no LS roster member with mpCode={mp_code}")
        member = matches[0]
        name = (member.get("mpName") or "").strip()
        same_name = [m for m in rows if (m.get("mpName") or "").strip() == name and int(m.get("mpCode") or 0) != mp_code]
        if same_name:
            self.log(
                f"WARNING: LS roster has {len(same_name)} other entr(y/ies) named {name!r}; "
                "exact-name filtering cannot distinguish them from mpCode "
                f"{mp_code} (no member code in the question list)."
            )
        return member

    def ls_portal_sessions(self, loksabha: int) -> list[dict]:
        """Session calendar (sessionNo + sessionPeriod + dates) for one Lok Sabha."""
        r = self.session.get(LS_PORTAL_SESSIONS_API, headers=HEADERS, timeout=45)
        r.raise_for_status()
        for block in r.json():
            if int(block.get("loksabha") or 0) == loksabha:
                return block.get("sessions") or []
        return []

    def rs_portal_sessions(self) -> list[dict]:
        """The Rajya Sabha session calendar: every session since 1952.

        The Council of States is permanent, so its sessions are numbered
        continuously and the catalogue is one flat list — no term to select.
        Live-verified 2026-08-14: 271 entries, session 1 (1952) through 271
        (2026), every one carrying `sittingDates`, none empty.
        """
        r = self.session.get(RS_PORTAL_SESSIONS_API, headers=HEADERS, timeout=45)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else []

    def session_catalog(self, house: str, loksabha: int | None = None) -> list[SessionEntry]:
        """Both Houses' session calendars in one shape.

        The two sources disagree on everything but the idea: the Lok Sabha
        nests `sessionNo`/`sessionPeriod`/`dates` under a term block, the Rajya
        Sabha returns `session`/`sittingDates` flat. A caller asking "which
        sessions exist" should not have to care which it asked about.

        **A catalogue is not a coverage statement.** RS session 264 appears
        here with sitting dates and returns zero questions from rsdoc. This
        answers "when did the House sit", never "what can be fetched".
        """
        out: list[SessionEntry] = []
        if house == "rs":
            for block in self.rs_portal_sessions():
                dates = [_portal_date_iso(d) for d in (block.get("sittingDates") or [])]
                out.append(SessionEntry(
                    house="rs", loksabha=None, session=int(block.get("session") or 0),
                    periods=[], sitting_dates=sorted(d for d in dates if d),
                ))
        else:
            terms = [loksabha] if loksabha is not None else self.ls_portal_terms()
            for lk in terms:
                for block in self.ls_portal_sessions(lk):
                    dates = [_portal_date_iso(d) for d in (block.get("dates") or [])]
                    out.append(SessionEntry(
                        house="ls", loksabha=lk, session=int(block.get("sessionNo") or 0),
                        # sessionPeriod is a LIST: the 17th Lok Sabha's third
                        # session carries two, the budget session split by
                        # COVID. Reading [0] loses half a session.
                        periods=list(block.get("sessionPeriod") or []),
                        sitting_dates=sorted(d for d in dates if d),
                    ))
        return sorted(out, key=lambda e: (e.loksabha or 0, e.session))

    def ls_portal_terms(self) -> list[int]:
        """Every Lok Sabha number the session-dates endpoint knows about."""
        r = self.session.get(LS_PORTAL_SESSIONS_API, headers=HEADERS, timeout=45)
        r.raise_for_status()
        return sorted(
            int(b["loksabha"]) for b in (r.json() or [])
            if str(b.get("loksabha") or "").strip().isdecimal()
        )

    def ls_question_list_page(self, loksabha: int, session_number: int, page_no: int, page_size: int = 100) -> list[dict]:
        """One page of the sansad.in LS portal question list.

        Live-verified contract (2026-07-17): `sessionNumber` is the honored
        session param — `sessionNo` is silently ignored (endpoint falls back
        to the latest session). It is LS-relative ("8" for Monsoon 2026),
        never the continuous site number ("271"). Rows carry member NAMES,
        no mpCode.

        Rows carry no inline text at all: `questionText` and `answerText` are
        both null on every row (verified 2026-07-23 across a full 1,000-row
        session). Both live only in the linked `questionsFilePath` PDF, one
        distinct PDF per question.

        `page_no` is 1-indexed — the portal answers `pageNo=0` with HTTP 500,
        not an empty list. Use `paginate_ls_question_list` to walk a whole
        session without reimplementing the loop.
        """
        rows, declared = self._ls_question_list_block(
            loksabha, session_number, page_no, page_size)
        # The pager reads the declared total from here rather than from a second
        # return value, so this method's signature stays what five callers and
        # every test already expect. It is reset before each call, so a stubbed
        # page method reports no total instead of the previous page's.
        self._last_ls_declared_total = declared
        return rows

    #: Set by `ls_question_list_page` from the envelope it just read. `None`
    #: means the last page declared no `totalRecordSize` — or that something
    #: replaced the page method and never declared one.
    _last_ls_declared_total: int | None = None

    def _ls_question_list_block(
        self, loksabha: int, session_number: int, page_no: int, page_size: int = 100
    ) -> tuple[list[dict], int | None]:
        """One page, plus the session total the envelope declares.

        `None` for the total means the envelope OMITTED the field, which is not
        the same statement as a declared zero: a session with no questions is a
        real state, and reading the two the same way turns a good empty read
        into a reconciliation failure.
        """
        if page_no < 1:
            raise ValueError(
                f"page_no is 1-indexed (the LS portal returns HTTP 500 for pageNo=0); got {page_no}"
            )
        r = self.session.get(
            LS_PORTAL_QUESTION_LIST_API,
            params={"lkNo": loksabha, "sessionNumber": session_number, "pageNo": page_no, "pageSize": page_size, "locale": "en"},
            headers=HEADERS,
            timeout=60,
        )
        r.raise_for_status()
        data = r.json()
        rows: list[dict] = []
        declared: int | None = None
        for block in data if isinstance(data, list) else []:
            rows.extend(block.get("listOfQuestions") or [])
            if declared is None:
                raw = block.get("totalRecordSize")
                if raw is not None and str(raw).strip().isdecimal():
                    declared = int(raw)
        return rows, declared

    @staticmethod
    def _ls_row_id(row: dict) -> tuple:
        """What makes a question row distinct: its number on its sitting day."""
        return (row.get("quesNo"), row.get("date"), row.get("type"))

    def paginate_ls_question_list(
        self,
        loksabha: int,
        session_number: int,
        page_size: int = 100,
        *,
        min_page_size: int = 25,
        floor_retries: int = 4,
        recover_after: int = 4,
        max_consecutive_skips: int = 4,
        skipped: list[tuple[int, int]] | None = None,
        totals: dict | None = None,
    ) -> Iterator[dict]:
        """Every question row for one LS session, in portal order.

        Pages from 1 (the portal is 1-indexed) and stops on the first EMPTY
        page, pausing `self.sleep` between requests like every other crawl loop
        here. An empty page is the only end-of-data signal; an error is not.

        **A 500 is a page-size symptom, not the end of the session.** Measured
        against Lok Sabha 13 on 2026-08-15: session 9 serves page 1 at
        page_size 500 and returns HTTP 500 at 1000; session 12 serves at 100 and
        fails at 500; every session from 2 to 14 serves at page_size 1. The
        older the session, the smaller the page it will answer. Because
        `LS_PORTAL_PAGE_SIZE` is 1000, a term-wide enumeration of LS 13 failed
        every window from 9 to 14 and recorded them as unavailable — six
        sessions, February 2002 to February 2004, that the portal holds and
        will serve.

        So on a 5xx this halves the page size and retries the SAME offset,
        down to `min_page_size`. Halving preserves offset alignment exactly:
        an offset reached as page n of size s is page 2n-1 of size s/2.

        **And a page that fails at the floor is skipped, not fatal.** LS 13
        session 8 returns 1,000 rows on page 1, HTTP 500 on page 2, and 1,000
        rows again on page 3. Stopping at the first failure would discard
        everything after it while looking like a completed crawl. Each skipped
        offset range is appended to `skipped` so the caller can report the hole
        rather than publish a total that quietly omits it.

        **And the walk CLIMBS BACK.** Degrading is one-way otherwise, so a
        single transient 5xx at the working size finished the session at half
        that size, or at the floor after a few of them. A walk at page_size 25
        pays forty times the requests of one at 1000, and every extra request
        is another chance to fail: across one LS 13 run the loss rose from 1.0%
        to 43.0% as the size ratcheted down. After `recover_after` consecutive
        good pages the walk doubles the size again, never past the caller's,
        and only where the offset lands on the bigger page's boundary.

        A size that fails TWICE is abandoned for the session. That bounds the
        cost of probing at one wasted request per attempt, and stops the walk
        asking an old session for 1000 rows over and over.

        **And `max_consecutive_skips` in a row ends the walk.** An empty page
        is the only end-of-data signal, and a skipped page makes no statement
        at all — so a session that answers every page with a 5xx has no
        stopping condition. Measured 2026-08-16 against a portal that fails
        everything: the walk passed 4,000 requests and was still going. That
        is an unbounded crawl, not a slow one. An unbroken run of skips is
        therefore read as "this session cannot be walked", the walk ends, and
        `skipped` tells the caller the result is a hole rather than a total.

        **And an empty page is not proof the session ended.** Pass a dict as
        `totals` and it is filled with `declared` (the envelope's
        `totalRecordSize`), `yielded`, `repeated_page`, and `complete`. The
        declared figure is a session total — see `LS_PORTAL_PAGE_SIZE` for the
        measurement — so a walk that yields fewer rows than the portal claims
        has been truncated by something the walk cannot see. `complete` is
        `None` when the envelope declares no total, because a missing field is
        not a verdict either way.

        **A portal that ignores `pageNo` also passes a count check.** This API
        mishandles that parameter already (`pageNo=0` is an HTTP 500), and a
        server re-serving page one would satisfy any row count by padding it
        with copies. So a page whose rows carry exactly the previous page's
        question ids ends the walk and sets `repeated_page`.

        `totals` is only final once the walk is exhausted. A caller that stops
        early — `--max-records` — leaves it mid-flight by design.
        """
        if totals is not None:
            totals.update({"declared": None, "yielded": 0, "repeated_page": False,
                           "complete": None})

        def _settle() -> None:
            if totals is None:
                return
            declared = totals["declared"]
            # A repeat decides the verdict on its own, because it is direct
            # evidence of truncation. Older envelopes declare no total, and
            # reading `complete` as None there filed a KNOWN truncation as
            # finished — and the caller skips a finished window on every later
            # run, so the loss is permanent.
            if totals["repeated_page"]:
                totals["complete"] = False
            elif declared is None:
                totals["complete"] = None
            else:
                totals["complete"] = totals["yielded"] >= declared

        page_no, size, offset = 1, page_size, 0
        # The size to return to after stepping over a bad page. A page that
        # fails even at the floor is bad at every size, so the failure says
        # nothing about the pages after it; without restoring, the walk
        # finishes the session at the floor and pays forty times the requests
        # for the rest of it. Only a size that has actually SERVED a page in
        # this session is restored, so a session that cannot do 1000 is never
        # asked for 1000 twice, and `None` means nothing has worked yet.
        last_good: int | None = None
        # Failures at the floor are usually TRANSIENT, not structural. Measured
        # on LS 13 session 9: twenty-five offsets were skipped as unavailable
        # and every one of them returned its rows when asked again a minute
        # later. Skipping on the first floor failure threw away 625 recoverable
        # records while reporting them as a source-side hole, which is the
        # worst kind of wrong — a loss that documents itself as a finding.
        attempts = 0
        # How many times each page size has failed here, and how many good
        # pages have run since the last change. Two failures at a size retire
        # it for the session; `recover_after` good pages earn a climb.
        failures: dict[int, int] = {}
        streak = 0
        # Consecutive skipped pages, and the number of rows already yielded.
        # `served` is the true position; `offset` is the paging cursor, and a
        # degrade can put the cursor BEHIND the position because a coarser
        # page's boundary lies behind the rows it already produced. Yielding
        # from the cursor then served 25 rows twice.
        skips, served = 0, 0
        # The question ids of the page just served, so a page that repeats them
        # can be told from a page that continues.
        prev_ids: set | None = None
        while True:
            try:
                self._last_ls_declared_total = None
                rows = self.ls_question_list_page(loksabha, session_number, page_no, size)
                declared = self._last_ls_declared_total
                if totals is not None and declared is not None and totals["declared"] is None:
                    totals["declared"] = declared
            except Exception as exc:  # noqa: BLE001 - re-raised below unless 5xx
                if "HTTP 5" not in str(exc):
                    raise
                failures[size] = failures.get(size, 0) + 1
                streak = 0
                if size > min_page_size:
                    size = _halve_to_multiple(size, min_page_size)
                    page_no = offset // size + 1
                    self.log(
                        f"LS {loksabha}:{session_number} offset {offset}: HTTP 5xx; "
                        f"retrying at page_size={size}")
                    time.sleep(self.sleep)
                    continue
                if attempts < floor_retries:
                    attempts += 1
                    backoff = self.sleep * (2 ** attempts)
                    self.log(
                        f"LS {loksabha}:{session_number} offset {offset}: HTTP 5xx at "
                        f"page_size={size}; retry {attempts}/{floor_retries} in {backoff:.0f}s")
                    time.sleep(backoff)
                    continue
                # Floor reached, retries exhausted: skip this page and keep
                # going. `offset` only ever increases here — an earlier version
                # restored the page size by flooring the page number, which
                # moved the offset BACK into the page that had just failed and
                # span forever (59 requests against one offset before it was
                # caught).
                self.log(
                    f"LS {loksabha}:{session_number} offset {offset}-{offset + size - 1}: "
                    f"HTTP 5xx at page_size={size}; SKIPPED, continuing past it")
                if skipped is not None:
                    skipped.append((offset, offset + size - 1))
                attempts = 0
                skips += 1
                if skips >= max_consecutive_skips:
                    self.log(
                        f"LS {loksabha}:{session_number}: {skips} pages skipped in a row; "
                        "the session cannot be walked — stopping. The result is INCOMPLETE.")
                    _settle()
                    return
                offset += size
                # Restore the coarser page only where it lands exactly on the
                # current offset. Every size is a multiple of `min_page_size`
                # and every offset advances by one of them, so alignment does
                # occur; when it does not, the walk simply continues at the
                # floor rather than guessing a boundary and stepping over rows.
                candidate = last_good or min_page_size
                if candidate > size and offset % candidate == 0:
                    size = candidate
                page_no = offset // size + 1
                time.sleep(self.sleep)
                continue
            if not rows:
                _settle()
                return
            ids = {self._ls_row_id(row) for row in rows}
            if prev_ids is not None and ids == prev_ids:
                self.log(
                    f"LS {loksabha}:{session_number} page {page_no}: the portal re-served the "
                    f"previous page's {len(ids)} question(s) — it is ignoring pageNo. Stopping. "
                    "The result is INCOMPLETE.")
                if totals is not None:
                    totals["repeated_page"] = True
                _settle()
                return
            prev_ids = ids
            last_good, attempts, skips = size, 0, 0
            streak += 1
            start = (page_no - 1) * size
            fresh = rows[max(0, served - start):]
            yield from fresh
            if totals is not None:
                totals["yielded"] += len(fresh)
            served = max(served, start + len(rows))
            offset += size
            # Climb back toward the caller's page size. The offset must land on
            # the bigger page's boundary, or the next request would step over
            # rows, and a size that has already failed twice is not asked again.
            target = min(size * 2, page_size)
            if (streak >= recover_after and target > size
                    and failures.get(target, 0) < 2 and offset % target == 0):
                self.log(
                    f"LS {loksabha}:{session_number} offset {offset}: "
                    f"{streak} good pages; trying page_size={target}")
                size, streak = target, 0
            page_no = offset // size + 1
            time.sleep(self.sleep)

    @staticmethod
    def _ls_portal_date(value: str | None) -> str:
        """'dd.mm.yyyy' -> ISO; passthrough-truncate like parse_ls_date on failure.

        Older rows sometimes pad a single-digit month with a space instead of a
        zero — `25. 4.2001` for 25 April 2001. `%d.%m.%Y` rejects that, and the
        passthrough then wrote the raw string into the record's `date`, which
        `stable_key` embeds: the key became `LS|U|5669|25. 4.2001`. Eight rows
        of Lok Sabha 13 carry it (8 of 34,849), so it is rare enough to have
        survived unnoticed and damaging enough to break a key permanently.

        Interior spaces are stripped before parsing rather than special-cased,
        because the fault is padding and not a different format. The
        passthrough is kept for anything still unparseable — a date we cannot
        read must stay visibly wrong rather than be guessed at.
        """
        if not value:
            return ""
        value = value.strip()
        for candidate in (value, value.replace(" ", "")):
            try:
                return datetime.strptime(candidate, "%d.%m.%Y").strftime("%Y-%m-%d")
            except ValueError:
                continue
        return value[:10]

    def _ls_portal_record(
        self,
        row: dict,
        *,
        run_id: str,
        loksabha: int,
        session_number: int,
        mp_code: int | None = None,
    ) -> dict:
        """One portal question-list row as a manifest record.

        `mp_code` is None for member-less session enumeration: the LS question
        list carries member NAMES and no code, so a code is only known when the
        caller pinned one. Recording 0 would assert a member that does not
        exist, so the field stays absent and `found_via_query` names the
        session instead.
        """
        date = self._ls_portal_date(row.get("date"))
        qtype = (row.get("type") or "").strip()
        qno = str(row.get("quesNo") or "").strip()
        askers = [(m or "").strip() for m in (row.get("member") or []) if (m or "").strip()]
        return {
            "key": stable_key("Lok Sabha", qtype, qno, date),
            "run_id": run_id,
            "kind": "qa",
            "house": "Lok Sabha",
            "title": (row.get("subjects") or "").strip(),
            "date": date,
            "qtype": qtype,
            "qno": qno,
            "ministry": (row.get("ministry") or "").strip(),
            "askers": askers,
            # The portal question list DOES carry inline text for older
            # sessions, and this mapper used to drop it. Both fields are null
            # on every modern row, so nothing noticed while the only caller was
            # the per-member path on the current term. Sampled 2026-08-14: Lok
            # Sabha 14 (2007), 15 (2010-2014) and 16 up to May 2015 return 100%
            # on both; every session from 16/5 (Aug 2015) onward returns null.
            # Carrying them costs nothing where they are empty and is the whole
            # value of the record where they are not — matching `_rs_record`,
            # which has always carried its equivalents.
            "question_text": row.get("questionText"),
            "answer_text": row.get("answerText"),
            "answer_text_hindi": row.get("answerTextHindi"),
            "pdf_url": row.get("questionsFilePath"),
            "pdf_url_hindi": row.get("questionsFilePathHindi"),
            "mp_code": mp_code,
            "source": LS_PORTAL_SOURCE,
            "found_via_query": (
                f"mp_code:{mp_code}" if mp_code is not None
                else f"ls_session:{loksabha}:{session_number}"
            ),
            "session": str(session_number),
            "loksabhanumber": str(loksabha),
            "probed_at": now(),
        }

    def probe_ls_mpcode(
        self,
        seen: set[str],
        *,
        mp_code: int,
        from_date: str | None,
        to_date: str | None,
        qtype_filter: str | None,
        max_records: int | None,
        download: bool,
    ) -> int:
        """Per-member LS retrieval by roster mpCode.

        The LS question list has no member code in its rows, so retrieval is
        roster-resolved EXACT-name filtering over session-bounded lists — not
        prefix matching. The term window defaults to the member's
        lastLoksabha (the roster's term marker).
        """
        member = self.resolve_ls_member(mp_code)
        name = (member.get("mpName") or "").strip()
        loksabha = int(member.get("lastLoksabha") or 0)
        self.log(
            f"LS mpCode {mp_code} = {name!r} (lastLoksabha {loksabha}). "
            "NOTE: LS identification is an exact-name join — the question "
            "list carries names, not codes. RS retrieval by mp_code is "
            "code-pinned; LS is name-pinned after roster resolution."
        )
        run_id = self.runlog.start(
            kind="qa",
            # max_records is enforced below, so it MUST appear here: the
            # corpus-truncation audit in docs/SCHEMAS.md reads scope to tell a
            # capped crawl from a thin source, and an omitted cap reads as
            # "no cap" — exactly the misclassification that audit exists to stop.
            scope={"house": "ls", "mp_code": mp_code, "member": name, "loksabha": loksabha,
                   "from_date": from_date, "to_date": to_date, "download": download,
                   "max_records": max_records},
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        added = 0
        sessions = self.ls_portal_sessions(loksabha)
        for session in sessions:
            ses_no = int(session.get("sessionNo") or 0)
            page_no = 1
            while True:
                rows = self.ls_question_list_page(loksabha, ses_no, page_no)
                if not rows:
                    break
                drifted = 0
                for row in rows:
                    row_ses = (row.get("sessionNo") or "").strip()
                    if row_ses and row_ses != str(ses_no):
                        # Drift guard: the endpoint silently ignores unknown
                        # session params — never let another session's rows
                        # leak into this bucket unmarked.
                        drifted += 1
                        continue
                    date = self._ls_portal_date(row.get("date"))
                    if not date_in_range(date, from_date, to_date):
                        continue
                    qtype = (row.get("type") or "").strip()
                    if qtype_filter and qtype.lower() != qtype_filter:
                        continue
                    members = [(m or "").strip() for m in (row.get("member") or [])]
                    if name not in members:
                        continue
                    rec = self._ls_portal_record(row, run_id=run_id, loksabha=loksabha, session_number=ses_no, mp_code=mp_code)
                    if rec["key"] in seen:
                        continue
                    if download and rec.get("pdf_url"):
                        qtype_seg = safe_filename_segment((rec["qtype"] or "U").upper()[:1])
                        qno_seg = safe_filename_segment(rec["qno"] or "X")
                        fname = f"{qtype_seg}{qno_seg}_{loksabha}_{ses_no}.pdf"
                        pdf_path = self.pdf_dir / "ls" / fname
                        if self.write_pdf(rec["pdf_url"], pdf_path, PDF_HEADERS):
                            rec["pdf_path"] = str(pdf_path.relative_to(self.out_dir))
                    rec.setdefault("language_classified", ["en"])
                    self._enrich_askers(rec)
                    self.append(rec)
                    seen.add(rec["key"])
                    added += 1
                    if max_records is not None and added >= max_records:
                        self.runlog.finish(added=added)
                        return added
                if drifted:
                    self.log(f"WARNING: LS session {ses_no} page {page_no}: {drifted} row(s) carried a different sessionNo — skipped (endpoint session drift).")
                page_no += 1
                time.sleep(self.sleep)
            self.log(f"LS session {ses_no}: running total added={added}")
        self.runlog.finish(added=added)
        return added

    def probe_ls_all(
        self,
        seen: set[str],
        *,
        from_date: str,
        to_date: str,
        qtype_filter: str | None,
        max_records: int | None,
        download: bool,
        reset_windows: frozenset[str] = frozenset(),
    ) -> int:
        run_id = self.runlog.start(
            kind="qa",
            scope={
                "house": "ls",
                "mode": "all",
                "from_date": from_date,
                "to_date": to_date,
                "qtype": qtype_filter,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        states = self.load_window_states()
        added = 0
        for w_from, w_to in month_windows(from_date, to_date):
            window_id = f"ls:{w_from}..{w_to}"
            prior = states.get(window_id)
            if (
                window_id not in reset_windows
                and prior is not None
                and prior.get("status") == "complete"
                and prior.get("qtype") == qtype_filter
            ):
                self.log(f"LS window {window_id} already complete — skipping")
                continue
            self.log(f"LS window {window_id} (member-less enumeration)")
            bkt_t0 = time.monotonic()
            bkt_raw = bkt_after_date = bkt_kept = bkt_skipped_seen = 0
            bkt_error: str | None = None
            try:
                for item in self.ls_search_all("", "", None, date_range=(w_from, w_to)):
                    bkt_raw += 1
                    md = item.get("metadata", {})
                    date = md_value(md, "dc.date.issued")
                    qtype = md_value(md, "dc.identifier.questiontype")
                    qno = md_value(md, "dc.identifier.questionnumber")
                    if qtype_filter and (qtype or "").strip().lower() != qtype_filter:
                        continue
                    if not date_in_range(date, w_from, w_to):
                        continue
                    bkt_after_date += 1
                    if not item.get("uuid"):
                        continue
                    key = stable_key("Lok Sabha", qtype, qno, date)
                    if key in seen:
                        bkt_skipped_seen += 1
                        continue
                    rec = self._ls_record(item, run_id=run_id, group="all", query="", ministry="")
                    if download:
                        self._ls_attach_pdf(rec)
                        time.sleep(self.sleep)
                    rec.setdefault("language_classified", ["en"])
                    self._enrich_askers(rec)
                    self.append(rec)
                    seen.add(key)
                    added += 1
                    bkt_kept += 1
                    if max_records is not None and added >= max_records:
                        self._record_bucket(
                            kind="ls_qa_all", window=window_id, from_date=w_from, to_date=w_to,
                            raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                            kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                            elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                            error=None,
                        )
                        self.log(f"LS window {window_id} stopped at max_records — window left incomplete")
                        self.runlog.finish(added=added)
                        return added
            except Exception as exc:  # noqa: BLE001
                bkt_error = f"{type(exc).__name__}: {exc}"
                self.log(f"LS window {window_id} failed: {exc}")
                self.runlog.record_error(where=f"ls/{window_id}", exc=exc)
            self._record_bucket(
                kind="ls_qa_all", window=window_id, from_date=w_from, to_date=w_to,
                raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                error=bkt_error,
            )
            self.record_window({
                "window_id": window_id,
                "house": "ls",
                "from_date": w_from,
                "to_date": w_to,
                "qtype": qtype_filter,
                "status": "suspect" if bkt_error else "complete",
                "kept": bkt_kept,
                "errors": 1 if bkt_error else 0,
                "run_id": run_id,
                "recorded_at": now(),
            })
        self.runlog.finish(added=added)
        return added

    def probe_rs_all(
        self,
        seen: set[str],
        *,
        sessions: Iterable[int],
        from_date: str | None,
        to_date: str | None,
        qtype_filter: str | None,
        max_records: int | None,
        download: bool,
        reset_windows: frozenset[str] = frozenset(),
    ) -> int:
        sessions_list = list(sessions)
        run_id = self.runlog.start(
            kind="qa",
            scope={
                "house": "rs",
                "mode": "all",
                "sessions": sessions_list,
                "from_date": from_date,
                "to_date": to_date,
                "qtype": qtype_filter,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        states = self.load_window_states()
        added = 0
        for ses_no in sessions_list:
            window_id = f"rs:{ses_no}"
            prior = states.get(window_id)
            if (
                window_id not in reset_windows
                and prior is not None
                and prior.get("status") == "complete"
                and prior.get("qtype") == qtype_filter
                and prior.get("from_date") == from_date
                and prior.get("to_date") == to_date
            ):
                self.log(f"RS window {window_id} already complete — skipping")
                continue
            self.log(f"RS window {window_id} (member-less enumeration)")
            bkt_t0 = time.monotonic()
            bkt_raw = bkt_after_date = bkt_kept = bkt_skipped_seen = 0
            bkt_error: str | None = None
            try:
                for row in self.rs_search_session(ses_no, "", member_name=None):
                    bkt_raw += 1
                    date = rs_date_iso(row.get("ans_date"))
                    qtype = (row.get("qtype") or "").strip()
                    if qtype_filter and qtype.lower() != qtype_filter:
                        continue
                    if not date_in_range(date, from_date, to_date):
                        continue
                    bkt_after_date += 1
                    qno = str(row.get("qno") or "").split(".")[0]
                    key = stable_key("Rajya Sabha", qtype, qno, date)
                    if key in seen:
                        bkt_skipped_seen += 1
                        continue
                    rec = self._rs_record(row, run_id=run_id, found_via="")
                    if download:
                        self._rs_attach_pdf(rec)
                        time.sleep(self.sleep)
                    rec.setdefault("language_classified", ["en"])
                    self._enrich_askers(rec)
                    self.append(rec)
                    seen.add(key)
                    added += 1
                    bkt_kept += 1
                    if max_records is not None and added >= max_records:
                        self._record_bucket(
                            kind="rs_qa_all", window=window_id, session=ses_no,
                            raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                            kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                            elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                            error=None,
                        )
                        self.log(f"RS window {window_id} stopped at max_records — window left incomplete")
                        self.runlog.finish(added=added)
                        return added
            except Exception as exc:  # noqa: BLE001
                bkt_error = f"{type(exc).__name__}: {exc}"
                self.log(f"RS window {window_id} failed: {exc}")
                self.runlog.record_error(where=f"rs/{window_id}", exc=exc)
            self._record_bucket(
                kind="rs_qa_all", window=window_id, session=ses_no,
                raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                error=bkt_error,
            )
            self.record_window({
                "window_id": window_id,
                "house": "rs",
                "ses_no": ses_no,
                "from_date": from_date,
                "to_date": to_date,
                "qtype": qtype_filter,
                "status": "suspect" if bkt_error else "complete",
                "kept": bkt_kept,
                "errors": 1 if bkt_error else 0,
                "run_id": run_id,
                "recorded_at": now(),
            })
        self.runlog.finish(added=added)
        return added

    def probe_ls_sessions(
        self,
        seen: set[str],
        *,
        loksabha: int,
        sessions: Iterable[int],
        from_date: str | None,
        to_date: str | None,
        qtype_filter: str | None,
        max_records: int | None,
        download: bool,
        page_size: int = LS_PORTAL_PAGE_SIZE,
        reset_windows: frozenset[str] = frozenset(),
    ) -> int:
        """Member-less LS enumeration through the portal question list, by session.

        The sibling of `probe_ls_all`, which walks eLibrary DSpace in calendar
        months. This path asks the Lok Sabha's own question API for a whole
        session at a time, and the difference is not marginal (measured
        2026-08-14, lkNo 18 session 8, 4,500 records both ways):

        * **5 requests** here against ~18 per calendar month there;
        * the row carries `questionsFilePath`, so `pdf_url` is populated on
          100% of records. The DSpace record carries none, and every download
          from that path must first resolve item -> bundle -> bitstream. At the
          one-request-per-second floor that per-question saving outweighs the
          enumeration saving across a full backfill.

        Neither path carries text: `questionText` and `answerText` are null on
        every row (see `ls_question_list_page`). DSpace stays the right tool
        when the session calendar is unknown, and it alone carries
        `uuid`/`handle`/`uri`.

        The session-drift guard from `probe_ls_mpcode` is kept and matters more
        here: the endpoint silently ignores an unknown `sessionNumber` and
        answers from the latest session instead. Enumerating a Lok Sabha that
        never had session N would otherwise file Monsoon-2026 rows under it.
        """
        sessions_list = list(sessions)
        run_id = self.runlog.start(
            kind="qa",
            scope={
                "house": "ls",
                "mode": "all",
                "loksabha": loksabha,
                "sessions": sessions_list,
                "from_date": from_date,
                "to_date": to_date,
                "qtype": qtype_filter,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        states = self.load_window_states()
        added = 0
        for ses_no in sessions_list:
            window_id = f"ls:{loksabha}:{ses_no}"
            prior = states.get(window_id)
            if (
                window_id not in reset_windows
                and prior is not None
                and prior.get("status") == "complete"
                and prior.get("qtype") == qtype_filter
                and prior.get("from_date") == from_date
                and prior.get("to_date") == to_date
            ):
                self.log(f"LS window {window_id} already complete — skipping")
                continue
            self.log(f"LS window {window_id} (portal question list)")
            bkt_t0 = time.monotonic()
            bkt_raw = bkt_after_date = bkt_kept = bkt_skipped_seen = 0
            bkt_drifted = 0
            bkt_error: str | None = None
            # A consumer must be able to read the swap rate off the run rather
            # than infer it from the records.
            bkt_qno_before = self.qno_mismatches
            # Holes the pager stepped over. A 5xx is NOT end-of-session — it is
            # indistinguishable from a page that exists and could not be served,
            # so calling it "done" would truncate a session and report success.
            # The pager degrades the page size, retries at the floor, steps over
            # a page that still fails, and climbs back; anything it could not
            # serve lands here and leaves the window SUSPECT for re-crawl.
            bkt_skipped_ranges: list[tuple[int, int]] = []
            # What the portal says the session holds, against what the walk
            # actually read. An empty page ends the walk, and a portal that
            # stops serving mid-session produces one — so without this a short
            # read is filed `complete` and never re-crawled.
            bkt_totals: dict = {}
            try:
                for row in self.paginate_ls_question_list(
                    loksabha, ses_no, page_size, skipped=bkt_skipped_ranges,
                    totals=bkt_totals,
                ):
                    bkt_raw += 1
                    row_ses = (row.get("sessionNo") or "").strip()
                    if row_ses and row_ses != str(ses_no):
                        bkt_drifted += 1
                        continue
                    date = self._ls_portal_date(row.get("date"))
                    if not date_in_range(date, from_date, to_date):
                        continue
                    qtype = (row.get("type") or "").strip()
                    if qtype_filter and qtype.lower() != qtype_filter:
                        continue
                    bkt_after_date += 1
                    rec = self._ls_portal_record(
                        row, run_id=run_id, loksabha=loksabha, session_number=ses_no
                    )
                    if rec["key"] in seen:
                        bkt_skipped_seen += 1
                        continue
                    if download and rec.get("pdf_url"):
                        qtype_seg = safe_filename_segment((rec["qtype"] or "U").upper()[:1])
                        qno_seg = safe_filename_segment(rec["qno"] or "X")
                        pdf_path = self.pdf_dir / "ls" / f"{qtype_seg}{qno_seg}_{loksabha}_{ses_no}.pdf"
                        if self.write_pdf(rec["pdf_url"], pdf_path, PDF_HEADERS):
                            rec["pdf_path"] = str(pdf_path.relative_to(self.out_dir))
                            self.verify_document_qno(rec, pdf_path=pdf_path)
                        time.sleep(self.sleep)
                    else:
                        # Older sessions serve the answer inline and leave
                        # `questionsFilePath` blank, which is where the
                        # two proven cases live.
                        self.verify_document_qno(rec)
                    rec.setdefault("language_classified", ["en"])
                    self._enrich_askers(rec)
                    self.append(rec)
                    seen.add(rec["key"])
                    added += 1
                    bkt_kept += 1
                    if max_records is not None and added >= max_records:
                        self._record_bucket(
                            kind="ls_qa_sessions", window=window_id, session=ses_no,
                            raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                            kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                            qno_mismatches=self.qno_mismatches - bkt_qno_before,
                            declared_total=bkt_totals.get("declared"),
                            elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                            error=None,
                        )
                        self.log(f"LS window {window_id} stopped at max_records — window left incomplete")
                        self.runlog.finish(added=added)
                        return added
                if bkt_skipped_ranges:
                    holes = ", ".join(f"{lo}-{hi}" for lo, hi in bkt_skipped_ranges)
                    bkt_error = f"skipped offsets {holes}"
                    self.log(
                        f"LS window {window_id}: {len(bkt_skipped_ranges)} page(s) could not be "
                        f"served (offsets {holes}). Kept {bkt_kept} record(s). "
                        "The session is INCOMPLETE — window left suspect for re-crawl."
                    )
                    self.runlog.record_error(
                        where=f"ls/{window_id}",
                        exc=RuntimeError(f"pages skipped at offsets {holes}"),
                    )
                # Reported alongside a skipped page rather than instead of it.
                # The skipped offsets name WHERE the hole is; the shortfall says
                # how big the session was supposed to be, and either one alone
                # under-describes the result.
                if bkt_totals.get("complete") is False:
                    declared = bkt_totals.get("declared")
                    read = bkt_totals.get("yielded", 0)
                    cause = ("the portal re-served a page" if bkt_totals.get("repeated_page")
                             else "the walk ran out of pages")
                    shortfall = f"declared {declared} rows, read {read}"
                    bkt_error = f"{bkt_error}; {shortfall}" if bkt_error else shortfall
                    self.log(
                        f"LS window {window_id}: the portal declared {declared} row(s) and "
                        f"served {read} — {cause}. The session is INCOMPLETE — window left "
                        "suspect for re-crawl.")
                    self.runlog.record_error(
                        where=f"ls/{window_id}", exc=RuntimeError(shortfall),
                    )
            except Exception as exc:  # noqa: BLE001
                bkt_error = f"{type(exc).__name__}: {exc}"
                self.log(f"LS window {window_id} failed: {exc}")
                self.runlog.record_error(where=f"ls/{window_id}", exc=exc)
            if bkt_drifted:
                self.log(
                    f"WARNING: LS window {window_id}: {bkt_drifted} row(s) carried a different "
                    "sessionNo — skipped (endpoint session drift; the session may not exist)."
                )
            self._record_bucket(
                kind="ls_qa_sessions", window=window_id, session=ses_no,
                raw_returned=bkt_raw, after_date_filter=bkt_after_date,
                kept=bkt_kept, skipped_seen=bkt_skipped_seen,
                qno_mismatches=self.qno_mismatches - bkt_qno_before,
                declared_total=bkt_totals.get("declared"),
                elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                error=bkt_error,
            )
            self.record_window({
                "window_id": window_id,
                "house": "ls",
                "loksabha": loksabha,
                "ses_no": ses_no,
                "from_date": from_date,
                "to_date": to_date,
                "qtype": qtype_filter,
                "status": "suspect" if bkt_error else "complete",
                "kept": bkt_kept,
                "errors": 1 if bkt_error else 0,
                "run_id": run_id,
                "recorded_at": now(),
            })
        self.runlog.finish(added=added)
        return added

    # --- Tabled papers / title-search mode ---

    #: Terminal statuses for tabled-paper resume. "metadata_only" is
    #: deliberately NOT always-terminal: a --no-download pass followed by
    #: a downloads-enabled rerun must still fetch bitstreams for that item
    #: (the 2026-07-03 indiacode.py resume-staleness lesson).
    _TABLED_TERMINAL_STATUSES = frozenset({"downloaded", "no_bitstream_found"})

    def load_seen_statuses(self) -> dict[str, str]:
        """Map manifest key -> last recorded status (tabled-paper resume)."""
        seen: dict[str, str] = {}
        if not self.manifest.exists():
            return seen
        with self.manifest.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("key"):
                    seen[rec["key"]] = rec.get("status", "")
        return seen

    def search_titles(
        self,
        query: str,
        *,
        title_scoped: bool = True,
        size: int = 100,
        max_pages: int | None = None,
    ) -> Iterator[dict]:
        """Generic eLibrary discover search — no Q&A category filter.

        Reaches the DSpace records the Q&A-profiled paths cannot, e.g.
        Papers Laid on the Table. ``title_scoped`` wraps the query in a
        Solr ``title:(...)`` clause so matches stay on the record title
        rather than full text.
        """
        page = 0
        while True:
            q = f"title:({query})" if title_scoped else query
            params = [
                ("query", q),
                ("dsoType", "item"),
                ("page", str(page)),
                ("size", str(size)),
            ]
            url = f"{LS_API_BASE}/discover/search/objects?" + urlencode(params)
            r = self.session.get(url, headers=HEADERS, timeout=45)
            r.raise_for_status()
            result = r.json().get("_embedded", {}).get("searchResult", {})
            objects = result.get("_embedded", {}).get("objects", [])
            if not objects:
                return
            for obj in objects:
                item = obj.get("_embedded", {}).get("indexableObject")
                if item:
                    yield item
            page += 1
            if page >= result.get("page", {}).get("totalPages", 0):
                return
            if max_pages is not None and page >= max_pages:
                return
            time.sleep(self.sleep)

    def fetch_item_bitstreams(self, item_uuid: str, dest_dir: Path) -> tuple[list[dict], bool]:
        """Download every PDF bitstream of an item.

        Returns ``(provenance_rows, complete)``. ``complete`` is False
        when any listing request failed or any PDF download failed —
        callers must record a retryable status in that case, because an
        empty/partial result from a transient failure is otherwise
        indistinguishable from an item that genuinely has no PDF.

        Unlike ``ls_pdf_url`` (first PDF only), tabled papers can carry
        several bitstreams per item, so all are walked. PDFs stream to
        local disk via ``write_pdf`` — never buffered in memory.
        """
        r = self.session.get(f"{LS_API_BASE}/core/items/{item_uuid}/bundles", headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return [], False
        bundles = r.json().get("_embedded", {}).get("bundles", [])
        original = next((b for b in bundles if b.get("name") == "ORIGINAL"), None)
        if not original:
            return [], True
        bitstreams_url = original.get("_links", {}).get("bitstreams", {}).get("href")
        if not bitstreams_url:
            return [], True
        r2 = self.session.get(bitstreams_url, headers=HEADERS, timeout=30)
        if r2.status_code != 200:
            return [], False
        downloads: list[dict] = []
        complete = True
        for b in r2.json().get("_embedded", {}).get("bitstreams", []):
            name = b.get("name") or ""
            if not name.lower().endswith(".pdf"):
                continue
            content_url = b.get("_links", {}).get("content", {}).get("href")
            if not content_url:
                continue
            stem = safe_filename_segment(name[:-4])[:80]
            uuid_seg = safe_filename_segment((b.get("uuid") or "")[:8])
            dest = dest_dir / f"{stem}_{uuid_seg}.pdf"
            if not self.write_pdf(content_url, dest, HEADERS):
                complete = False
                continue
            sha = hashlib.sha256()
            with dest.open("rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    sha.update(chunk)
            downloads.append({
                "bitstream_uuid": b.get("uuid"),
                "name": name,
                "url": content_url,
                "dest": str(dest.relative_to(self.out_dir)),
                "sha256": sha.hexdigest(),
                "bytes": dest.stat().st_size,
            })
        return downloads, complete

    def _tabled_record(self, item: dict, *, run_id: str, query: str) -> dict:
        md = item.get("metadata", {})
        return {
            "key": f"TABLED|{item.get('uuid')}",
            "run_id": run_id,
            "kind": "tabled_paper",
            "record_type": "tabled_paper",
            "uuid": item.get("uuid"),
            "handle": item.get("handle"),
            "title": md_value(md, "dc.title"),
            "date_issued": md_value(md, "dc.date.issued"),
            "uri": md_value(md, "dc.identifier.uri"),
            "source": "elibrary.sansad.in",
            "query": query,
            "status": "metadata_only",
            "downloads": [],
            "probed_at": now(),
        }

    def probe_tabled(
        self,
        *,
        query: str,
        title_filter: str | None = None,
        title_scoped: bool = True,
        size: int = 100,
        max_pages: int | None = None,
        max_records: int | None = None,
        download: bool = True,
    ) -> int:
        run_id = self.runlog.start(
            kind="tabled_paper",
            scope={
                "query": query,
                "title_filter": title_filter,
                "title_scoped": title_scoped,
                "size": size,
                "max_pages": max_pages,
                "max_records": max_records,
                "download": download,
            },
            topic_name=self.topic.name,
            topic_path=self.topic_path,
            classifier_config=self.topic.classifier_config,
        )
        seen = self.load_seen_statuses()
        filt = re.compile(title_filter, re.IGNORECASE) if title_filter else None
        added = 0
        bkt_t0 = time.monotonic()
        bkt_raw = bkt_kept = bkt_skipped_seen = bkt_no_match = 0
        bkt_error: str | None = None
        try:
            for item in self.search_titles(query, title_scoped=title_scoped, size=size, max_pages=max_pages):
                bkt_raw += 1
                item_uuid = item.get("uuid")
                if not item_uuid:
                    continue
                title = md_value(item.get("metadata", {}), "dc.title")
                if filt and not filt.search(title or ""):
                    bkt_no_match += 1
                    continue
                key = f"TABLED|{item_uuid}"
                prior = seen.get(key)
                if prior in self._TABLED_TERMINAL_STATUSES:
                    bkt_skipped_seen += 1
                    continue
                if prior in ("metadata_only", "download_error") and not download:
                    bkt_skipped_seen += 1
                    continue
                rec = self._tabled_record(item, run_id=run_id, query=query)
                if download:
                    downloads, complete = self.fetch_item_bitstreams(item_uuid, self.pdf_dir / "tabled")
                    rec["downloads"] = downloads
                    if not complete:
                        # Transient listing/download failure — retryable,
                        # never terminal (distinct from true no-PDF items).
                        rec["status"] = "download_error"
                    elif downloads:
                        rec["status"] = "downloaded"
                    else:
                        rec["status"] = "no_bitstream_found"
                self.append(rec)
                seen[key] = rec["status"]
                added += 1
                bkt_kept += 1
                if max_records is not None and added >= max_records:
                    break
                time.sleep(self.sleep)
        except Exception as exc:  # noqa: BLE001
            bkt_error = f"{type(exc).__name__}: {exc}"
            self.runlog.record_error(where=f"tabled/{query}", exc=exc)
            hint = geo_fence_hint(exc)
            if hint:
                raise SystemExit(hint) from exc
            raise
        finally:
            # Bucket + finish run on every exit path — a partial run's
            # manifest rows must never carry a run_id absent from
            # _runs.jsonl.
            self.runlog.record_bucket(
                kind="tabled_paper", query=query, title_filter=title_filter,
                raw_returned=bkt_raw, no_match=bkt_no_match, kept=bkt_kept,
                skipped_seen=bkt_skipped_seen,
                elapsed_ms=round((time.monotonic() - bkt_t0) * 1000, 1),
                error=bkt_error,
            )
            self.runlog.finish(added=added)
        return added
