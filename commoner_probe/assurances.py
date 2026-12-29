# SPDX-License-Identifier: MIT
"""Government Assurances: the promises that ministers make in Parliament.

Digital Sansad lists every assurance of both houses, with its status:

    GET https://sansad.in/api_ls/govtAssurance/assurances?loksabha=18&session=7&page=1&size=1000
    GET https://sansad.in/api_rs/govtAssurance/assurances?sessionFrom=260&sessionTo=260&page=1&size=1000

Three things to know:

* An assurance number is not unique. One question can hold several promises, and
  SQ-18/07/21 names four rows. The key therefore adds a hash of the member and the
  subject and text.
* A status changes when the government acts. A later run appends a new row for a
  changed assurance, so the last row for a key is the current one and the earlier
  rows are its history.
* A session with no assurances answers with a total of zero. A listing shorter than
  its own total is an error.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from .base import safe_filename_segment
from .http_client import get_capped, is_saved_web_page, make_session, refuse_web_page
from .parliament_qa_api import stable_key
from .runlog import RunLog
from .verbatim_pdf_api import (
    HEADERS,
    LS_SESSION_DATES_API,
    PDF_HEADERS,
    RS_SESSION_DATES_API,
    date_to_iso,
)
from .wayback_recover import verify_pdf

LS_API = "https://sansad.in/api_ls/govtAssurance/assurances"
RS_API = "https://sansad.in/api_rs/govtAssurance/assurances"
PAGE_SIZE = 1000
_HOUSES = {"ls": "Lok Sabha", "rs": "Rajya Sabha"}
_STATUSES = {
    "pending": "pending", "fully implemented": "fully_implemented", "fimp": "fully_implemented",
    "partly implemented": "partly_implemented", "pimp": "partly_implemented", "dropped": "dropped",
}
_QTYPES = {"SQ": "Starred", "USQ": "Unstarred", "SNQ": "Short Notice"}
#: These change on every run and say nothing about the assurance itself.
_VOLATILE = frozenset({"run_id", "probed_at", "documents", "digest", "error"})


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


def _digest(record: dict[str, Any]) -> str:
    kept = {k: v for k, v in record.items() if k not in _VOLATILE}
    kept["urls"] = [d["url"] for d in record["documents"]]
    return hashlib.sha256(json.dumps(kept, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _name_twins(records: list[dict[str, Any]], seen: dict[str, dict[str, Any]]) -> None:
    """Give rows that share a key ``-2``, ``-3`` and so on, whatever their order today.

    A row takes the key of the earlier row with the same content. A changed row takes
    the free key whose earlier row shares the most fields with it.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(record["key"], []).append(record)
    for base, rows in groups.items():
        earlier = {}
        number = 1
        while (key := base if number == 1 else f"{base}-{number}") in seen:
            earlier[key] = seen[key]
            number += 1
        if len(rows) == 1 and len(earlier) < 2:
            continue
        waiting = []
        for row in rows:
            key = next((k for k, old in earlier.items() if old.get("digest") == row["digest"]), None)
            if key:
                row["key"] = key
                del earlier[key]
            else:
                waiting.append(row)
        for row in waiting:
            if earlier:
                key = max(earlier, key=lambda k: sum(earlier[k].get(f) == v for f, v in row.items()))
                del earlier[key]
            else:
                key = base if number == 1 else f"{base}-{number}"
                number += 1
            row["key"] = key


class AssuranceProbe:
    """Record every assurance of the chosen sessions, and changes on later runs."""

    def __init__(self, out_dir: Path, *, house: str = "both", loksabhas: list[int] | None = None,
                 sessions: list[int] | None = None, sleep: float = 0.5) -> None:
        if house not in {"ls", "rs", "both"}:
            raise ValueError("house must be one of: ls, rs, both")
        self.out_dir = out_dir
        self.houses = ["ls", "rs"] if house == "both" else [house]
        self.loksabhas = loksabhas or [18]
        self.sessions = set(sessions) if sessions else None
        self.sleep = sleep
        self.manifest = out_dir / "manifest.jsonl"
        self.session = make_session()
        self.runlog = RunLog(out_dir)

    def load_seen(self) -> dict[str, dict[str, Any]]:
        """The last row of each assurance."""
        seen: dict[str, dict[str, Any]] = {}
        if self.manifest.exists():
            with self.manifest.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("kind") == "govt_assurance":
                        seen[row["key"]] = row
        return seen

    def _get_json(self, url: str) -> Any:
        resp = self.session.get(url, headers=HEADERS, timeout=90)
        resp.raise_for_status()
        return resp.json()

    def buckets(self) -> list[tuple[str, int | None, int]]:
        """``(house, loksabha, session)`` for each session in scope, newest first."""
        found: list[tuple[str, int | None, int]] = []
        if "ls" in self.houses:
            catalog = {e["loksabha"]: e for e in self._get_json(LS_SESSION_DATES_API)}
            unknown = sorted(set(self.loksabhas) - set(catalog))
            if unknown:
                raise ValueError(f"no such Lok Sabha in the calendar: {unknown}")
            found += [("ls", number, int(s["sessionNo"])) for number in self.loksabhas
                      for s in catalog[number]["sessions"]]
        if "rs" in self.houses:
            found += [("rs", None, int(e["session"])) for e in self._get_json(RS_SESSION_DATES_API)]
        found = [b for b in found if self.sessions is None or b[2] in self.sessions]
        return sorted(found, key=lambda b: (b[0], -(b[1] or 0), -b[2]))

    def list_session(self, house: str, loksabha: int | None, session: int) -> list[dict[str, Any]]:
        """Every row the site holds for one session. Raise when it lists fewer than it counts."""
        scope = ({"loksabha": loksabha, "session": session} if house == "ls"
                 else {"sessionFrom": session, "sessionTo": session})
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            query = urlencode({**scope, "page": page, "size": PAGE_SIZE, "locale": "en"})
            data = self._get_json(f"{LS_API if house == 'ls' else RS_API}?{query}")
            total = data["_metadata"]["totalElements"]
            batch = data.get("records") or []
            rows += batch
            if len(rows) >= total or not batch:
                break
            page += 1
        if len(rows) != total:
            raise ValueError(f"the site counted {total} assurance(s) and listed {len(rows)}")
        return rows

    def _record(self, house: str, loksabha: int | None, session: int, row: dict[str, Any],
                run_id: str) -> dict[str, Any]:
        ls = house == "ls"
        number = _text(row.get("assuNo" if ls else "oassuNo")) or ""
        raw_date = _text(row.get("date"))
        promise_date = date_to_iso(raw_date) if ls and raw_date else raw_date
        qtype = _text(row.get("qtype")) if ls else _text(row.get("questionType"))
        qtype = _QTYPES.get(qtype or "", qtype)
        qno = _text(row.get("qno"))
        status = _text(row.get("status"))
        text = _text(row.get("textOfAssurance" if ls else "extent"))
        member, subject = _text(row.get("member")), _text(row.get("subject"))
        same = hashlib.sha256(f"{member}|{subject}|{text if ls else ''}".encode()).hexdigest()[:8]
        record = {
            "key": f"ASSURANCE|{'LS' if ls else 'RS'}|{loksabha or '-'}|{session}|{number}|{same}",
            "run_id": run_id,
            "kind": "govt_assurance",
            "record_type": "govt_assurance",
            "source": LS_API if ls else RS_API,
            "house": _HOUSES[house],
            "loksabha": loksabha,
            "session": session,
            "assurance_no": number,
            "category": _text(row.get("category" if ls else "source")),
            "qtype": qtype,
            "qno": qno,
            "question_key": stable_key(_HOUSES[house], qtype, qno, promise_date) if qno else None,
            "promise_date": promise_date,
            "ministry": _text(row.get("ministry")),
            "department": _text(row.get("department")),
            "member": member,
            "subject": subject,
            "text": text,
            "recorded_status": _STATUSES.get((status or "").lower()),
            "status_as_published": status,
            "implementation_record_no": _text(row.get("impRecordNo")),
            "extensions": row.get("extNo"),
            "extended_to": _text(row.get("extUpto")),
            "remarks": _text(row.get("remarks")),
            "documents": [{"role": role, "url": url, "path": None, "sha256": None}
                          for role, field in (("question", "url"), ("implementation_report", "irUrl"))
                          if (url := _text(row.get(field)))],
            "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        record["digest"] = _digest(record)
        return record

    def _keep_saved(self, record: dict[str, Any], prior: dict[str, Any] | None) -> None:
        """A new row still names the files that an earlier run saved from the same URLs."""
        saved = {d["url"]: d for d in (prior or {}).get("documents", []) if self._is_saved(d)}
        for document in record["documents"]:
            document.update({k: saved[document["url"]][k] for k in ("path", "sha256")}
                            if document["url"] in saved else {})

    def _download(self, record: dict[str, Any]) -> None:
        errors = []
        for document in record["documents"]:
            if self._is_saved(document):
                continue
            name = (f"{record['house'][0].lower()}s_{record['loksabha'] or 'rs'}_{record['session']}_"
                    f"{safe_filename_segment(record['assurance_no'])}_{document['role']}_"
                    f"{hashlib.sha256(document['url'].encode()).hexdigest()[:10]}.pdf")
            try:
                body = get_capped(self.session, document["url"], headers=PDF_HEADERS, timeout=120)
                refuse_web_page(body, document["url"])
                if not verify_pdf(body):
                    raise ValueError(f"{document['url']}: not a whole PDF, {len(body)} bytes")
            except Exception as exc:  # noqa: BLE001 - one file must not stop the run
                errors.append(f"{type(exc).__name__}: {exc}")
                self.runlog.record_error(f"download:{document['url']}", exc)
                continue
            dest = self.out_dir / "pdfs" / "assurances" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            document.update(path=dest.relative_to(self.out_dir).as_posix(),
                            sha256=hashlib.sha256(body).hexdigest())
            if self.sleep:
                time.sleep(self.sleep)
        if errors:
            record["error"] = ". ".join(errors)[:500]

    def _is_saved(self, document: dict[str, Any]) -> bool:
        path = self.out_dir / document["path"] if document.get("path") else None
        return bool(path and path.is_file() and not is_saved_web_page(path))

    def probe(self, *, download: bool = False, dry_run: bool = False,
              max_records: int | None = None) -> Iterator[dict[str, Any]]:
        """Yield each new or changed assurance as it is written.

        Afterwards ``runlog.statuses`` holds ``complete``, ``partial`` or ``failed``.
        """
        buckets = self.buckets()
        seen = self.load_seen()
        run_id = self.runlog.start(
            kind="govt_assurance", topic_name="", topic_path=None,
            scope={"houses": self.houses, "loksabhas": self.loksabhas,
                   "sessions": sorted(self.sessions) if self.sessions else None, "dry_run": dry_run})
        added = 0
        try:
            for house, loksabha, session in buckets:
                bucket = {"house": house, "loksabha": loksabha, "session": session}
                try:
                    rows = self.list_session(house, loksabha, session)
                    records = [self._record(house, loksabha, session, row, run_id) for row in rows]
                except Exception as exc:  # noqa: BLE001 - one session must not stop the run
                    self.runlog.record_bucket(**bucket, error=f"{type(exc).__name__}: {exc}")
                    continue
                _name_twins(records, seen)
                kept = 0
                for record in records:
                    prior = seen.get(record["key"])
                    if prior and prior.get("digest") == record["digest"] and not (
                            download and any(not self._is_saved(d) for d in prior["documents"])):
                        continue
                    self._keep_saved(record, prior)
                    if download and not dry_run:
                        self._download(record)
                    if not dry_run:
                        self.out_dir.mkdir(parents=True, exist_ok=True)
                        with self.manifest.open("a", encoding="utf-8") as handle:
                            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    kept += 1
                    added += 1
                    yield record
                    if max_records is not None and added >= max_records:
                        break
                self.runlog.record_bucket(**bucket, raw_returned=len(rows), kept=kept)
                if max_records is not None and added >= max_records:
                    break
                if self.sleep:
                    time.sleep(self.sleep)
        finally:
            if not dry_run:
                self.runlog.finish(added=added)
