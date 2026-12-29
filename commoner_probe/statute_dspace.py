# SPDX-License-Identifier: MIT
"""State Acts, rules and notifications from India Code.

The Ministry of Law and Justice runs India Code through NIC. In 2026 it moved
from ``indiacode.nic.in`` to ``indiacode.gov.in``, and from an old DSpace with
no API to DSpace 9 with one. This module reads the new site through
:mod:`commoner_probe.dspace_rest`.

**Every handle changed in the move, and old handles return 404.** Two fields
still join a record to one from the old site: ``act_id`` (the site's own number
for an Act) and ``actid`` (its longer key, such as ``AC_WB_90_...``).

Each Act, rule, notification and so on is an item of its own. Its
``dc.identifier.act_id`` names the Act it belongs to. Sections are items too.
They hold no file, so this module leaves them out.

**The site changes some PDFs each time it sends them.** The ``sha256`` of the same
document then differs between two downloads. ``source_md5`` is the site's own
checksum of the stored file. Use it to tell whether a document changed.

Central Acts are a separate community and are out of scope here.

``parse_browse_page``, ``parse_act_metadata``, ``parse_act_pdf_url`` and
``parse_subordinate_rows`` read the pages of the old site. They still serve for
copies in the Internet Archive.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import dspace_rest
from .base import safe_filename_segment
from .http_client import (
    get_capped,
    is_saved_web_page,
    is_web_page,
    make_session,
    refuse_web_page,
)
from .wayback_recover import verify_pdf

BASE_URL = "https://indiacode.nic.in"  # the old site, for the parsers below
API_ROOT = "https://indiacode.gov.in/server/api"
HANDLE_PREFIX = "123456789"

# The community handle of each state and union territory, read from
# /core/communities/search/top on 2026-12-29.
STATE_HANDLES: dict[str, str] = {
    "Andaman and Nicobar Islands": "1553",
    "Andhra Pradesh": "4",
    "Arunachal Pradesh": "5",
    "Assam": "6",
    "Bihar": "7",
    "Chandigarh": "8",
    "Chhattisgarh": "9",
    "Dadra and Nagar Haveli and Daman and Diu": "10",
    "Delhi": "11",
    "Goa": "12",
    "Gujarat": "13",
    "Haryana": "14",
    "Himachal Pradesh": "15",
    "Jammu and Kashmir": "16",
    "Jharkhand": "17",
    "Karnataka": "18",
    "Kerala": "19",
    "Ladakh": "20",
    "Lakshadweep": "21",
    "Madhya Pradesh": "22",
    "Maharashtra": "23",
    "Manipur": "24",
    "Meghalaya": "25",
    "Mizoram": "26",
    "Nagaland": "27",
    "Odisha": "28",
    "Puducherry": "29",
    "Punjab": "30",
    "Rajasthan": "31",
    "Sikkim": "32",
    "Tamil Nadu": "33",
    "Telangana": "34",
    "Tripura": "35",
    "Uttarakhand": "36",
    "Uttar Pradesh": "37",
    "West Bengal": "38",
}

# The site's document types. A type that is not listed here is still recorded,
# with ``instrument_type`` null.
INSTRUMENT_TYPES = {
    "ACT": "act", "RULE": "rule", "REGULATION": "regulation",
    "NOTIFICATION": "notification", "ORDER": "order", "CIRCULAR": "circular",
    "ORDINANCE": "ordinance", "STATUTE": "statute", "ACT_AMENDMENT": "act_amendment",
    "SCHEDULE": "schedule", "SCHEDULEORDER": "schedule_order",
    "APPENDIX": "appendix", "ANNEXURE": "annexure", "FORM": "form",
}

# (modal table id, instrument_type). Order matches the site's own button row.
SUBORDINATE_TABLES: tuple[tuple[str, str], ...] = (
    ("myTableRules", "rule"),
    ("myTableRegulation", "regulation"),
    ("myTableNotification", "notification"),
    ("myTableOrders", "order"),
    ("myTableCircular", "circular"),
    ("myTableOrdinances", "ordinance"),
    ("myTableStatutes", "statute"),
)

PUBLIC_LIBRARIES_HANDLES = {
    "Andhra Pradesh": "",
    "Arunachal Pradesh": "",
    "Bihar": "",
    "Chhattisgarh": "",
    "Goa": "",
    "Gujarat": "",
    "Haryana": "",
    "Karnataka": "",
    "Kerala": "",
    "Maharashtra": "",
    "Manipur": "",
    "Mizoram": "",
    "Odisha": "",
    "Rajasthan": "",
    "Tamil Nadu": "",
    "Telangana": "",
    "Uttar Pradesh": "",
    "Uttarakhand": "",
    "West Bengal": "614915",
}

# Sections are items without a file. One state can have thousands.
_NOT_SECTIONS = "-dc.identifier.collection:SECTION"
_AMENDMENT_RE = re.compile(r"\bamendment\b", re.IGNORECASE)
_HINDI_NAME = re.compile(r"hindi|hn\.pdf$|[\u0900-\u097f]", re.IGNORECASE)
# "Bengali", "Beng" and "engineering" hold "eng" too.
_ENGLISH_NAME = re.compile(r"english|(?<!b)eng(?![a-z])", re.IGNORECASE)
_OTHER_NAME = re.compile(
    r"bengali|bangla|marathi|gujarati|tamil(?![ _-]*nadu)|telugu|kannada|malayalam|punjabi|(?<![a-z])odia(?![a-z])|oriya|assamese|urdu"
    r"|nepali|konkani|manipuri|mizo(?!ram)|[\u0980-\u0dff\u0600-\u06ff]", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(value: str) -> str:
    return html.unescape(_TAG_RE.sub(" ", value)).strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# HTML parsing
# ---------------------------------------------------------------------------

def _own_handle(item: dict) -> str:
    return item["handle"].rsplit("/", 1)[-1]


def parse_browse_page(html_text: str) -> tuple[dict[str, str], int, int]:
    """Item handles on one browse page mapped to their titles, plus (shown_to, total) for pagination.

    Falls back to (len(handles), len(handles)) when the "Showing items"
    banner is absent (e.g. a state with 0 Acts), which naturally halts the
    caller's pagination loop.
    """
    handles: dict[str, str] = {}
    for tr_match in re.finditer(r'<tr.*?>(.*?)</tr>', html_text, flags=re.DOTALL | re.IGNORECASE):
        tr_text = tr_match.group(1)
        hm = re.search(r'href="/handle/123456789/(\d+)\?view_type=browse"', tr_text)
        if not hm:
            continue
        h = hm.group(1)

        tm = re.search(r'<td headers="t3"[^>]*>(.*?)</td>', tr_text, re.DOTALL | re.IGNORECASE)
        title = _strip_tags(tm.group(1)) if tm else ""

        if h not in handles:
            handles[h] = title

    m = re.search(r"Showing items (\d+) to (\d+) of (\d+)", html_text)
    if m:
        return handles, int(m.group(2)), int(m.group(3))
    return handles, len(handles), len(handles)


def parse_act_metadata(html_text: str) -> dict[str, str | None]:
    """Parse the ``itemDisplayTable`` metadata rows on an Act handle page."""
    fields: dict[str, str] = {}
    for m in re.finditer(
        r'<td class="metadataFieldLabel">([^<:]+):?&nbsp;</td>'
        r'<td[^>]*class="metadataFieldValue"[^>]*>(.*?)</td>',
        html_text,
    ):
        fields[m.group(1).strip()] = _strip_tags(m.group(2))
    return {
        "act_id": fields.get("Act ID"),
        "act_no": fields.get("Act Number"),
        "enactment_date": fields.get("Enactment Date"),
        "act_year": fields.get("Act Year"),
        "short_title": fields.get("Short Title"),
        "department": fields.get("Department"),
        "act_type": fields.get("Type"),
        "location": fields.get("Location"),
    }


def parse_act_pdf_url(html_text: str) -> str | None:
    m = re.search(r'href="(/bitstream/123456789/\d+/\d+/[^"]+\.pdf)"', html_text)
    return BASE_URL + m.group(1) if m else None


def parse_subordinate_rows(html_text: str, table_id: str) -> list[dict]:
    """Parse one subordinate-legislation modal table (Rules/Notifications/...).

    Rows are ``<tr>``-delimited in markup but the site's own HTML leaves
    ``<tr>`` unclosed, so rows are sliced between successive
    ``<td class="modaltd1">`` (date-cell) markers rather than trusting tag
    balance — the same defensive slicing pattern used for NeVA member cards.
    """
    block_m = re.search(rf'<table id="{table_id}"[^>]*>(.*?)</table>', html_text, re.DOTALL)
    if not block_m:
        return []
    block = block_m.group(1)
    starts = [m.start() for m in re.finditer(r'<td class="modaltd1">', block)]
    rows: list[dict] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(block)
        chunk = block[start:end]

        date_m = re.search(r'<td class="modaltd1">(.*?)</td>', chunk, re.DOTALL)
        instrument_date = _strip_tags(date_m.group(1)) if date_m else ""

        descs = re.findall(r'<td\s*class="modaltd2"[^>]*>(.*?)</td>', chunk, re.DOTALL)
        desc_en = _strip_tags(descs[0]) if len(descs) > 0 else ""
        desc_hi = _strip_tags(descs[1]) if len(descs) > 1 else ""

        file_cells = re.findall(r'<td\s*class="modaltd3"[^>]*>(.*?)</td>', chunk, re.DOTALL)
        for lang, cell in zip(("en", "hi"), file_cells):
            # NB: the site's own href values sometimes have a trailing space
            # before the closing quote (e.g. ``file=32.pdf "``) — capture up
            # to the quote and strip, rather than stopping at whitespace.
            link_m = re.search(
                r'href="/ViewFileUploaded\?path=([^/"]+)/([a-z]+individualfile)/&file=([^"]+)"',
                cell,
            )
            if not link_m:
                continue
            rows.append(
                {
                    "instrument_date": instrument_date or None,
                    "description": desc_en or None,
                    "description_hi": desc_hi or None,
                    "lang": lang,
                    "actid": link_m.group(1),
                    "folder": link_m.group(2),
                    "filename": link_m.group(3).strip(),
                }
            )
    return rows


def file_languages(names: list[str]) -> list[str | None]:
    """``en``, ``hi`` or None for each file of one item, in order.

    The site does not state a language. A file name can. Two files are the English
    text and then the Hindi one, unless their names say otherwise. In 400 Acts of
    Uttar Pradesh, the names gave a clue for 207 pairs, and one pair was reversed.
    """
    named = ["hi" if _HINDI_NAME.search(n) else "en" if _ENGLISH_NAME.search(n) else None
             for n in names]
    if len(names) != 2 or any(_OTHER_NAME.search(n) for n in names):
        return named
    other = {"en": "hi", "hi": "en"}
    if named[0] and named[1]:
        return named
    if named[0] or named[1]:
        return [named[0] or other[named[1] or ""], named[1] or other[named[0] or ""]]
    return ["en", "hi"]


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------

class IndiaCodeProbe:
    """Acquire India Code state Acts + amendments/rules/notifications with provenance."""

    def __init__(self, out_dir: Path, *, sleep: float = 1.0, rpp: int = 100) -> None:
        self.out_dir = out_dir
        self.sleep = sleep
        self.rpp = rpp
        self.manifest = out_dir / "manifest.jsonl"
        self.session = make_session()

    @property
    def _api(self) -> dspace_rest.DSpaceRest:
        return dspace_rest.DSpaceRest(API_ROOT, session=self.session, sleep=self.sleep)

    #: Statuses that mean "nothing left to do for this key" — a record with
    #: one of these can be skipped outright on a rerun. Anything else
    #: (``pending``, ``fetch_error``) is retried, so a metadata-only
    #: ``--no-download`` pass followed by a downloads-enabled rerun on the
    #: same corpus actually downloads the file and updates the manifest,
    #: instead of silently downloading to disk while leaving a stale
    #: ``pending`` row behind (no ``dest``/``sha256``) that a downstream
    #: reader would never discover.
    _TERMINAL_STATUSES = frozenset({"downloaded", "skipped_exists", "no_pdf_found"})

    def load_seen(self) -> dict[str, str]:
        """Return ``{key: last_known_status}`` from the existing manifest."""
        seen: dict[str, str] = {}
        if not self.manifest.exists():
            return seen
        with self.manifest.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("key"):
                    status = rec.get("status", "")
                    if rec.get("dest") and is_saved_web_page(self.out_dir / rec["dest"]):
                        status = "fetch_error"
                    seen[rec["key"]] = status
        return seen

    def append_manifest(self, record: dict) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with self.manifest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _scope(self, state_handle: str) -> str:
        return self._api.find(f"{HANDLE_PREFIX}/{state_handle}")["uuid"]

    def _acts(self, scope: str) -> Iterator[dict]:
        for item in self._api.search("dc.identifier.collection:ACT", scope=scope, page_size=self.rpp):
            if dspace_rest.first(item, "dc.identifier.collection") == "ACT":
                yield item

    def count_acts(self, state_handle: str) -> int:
        """How many Acts the site lists for one state."""
        return self._api.count("dc.identifier.collection:ACT", scope=self._scope(state_handle))

    def iter_act_handles(
        self,
        state_handle: str,
        query_re: re.Pattern | None = None,
        exclude_re: re.Pattern | None = None
    ) -> Iterator[str]:
        for item in self._acts(self._scope(state_handle)):
            title = item["name"]
            if query_re and not query_re.search(title):
                continue
            if exclude_re and exclude_re.search(title):
                continue
            yield _own_handle(item)

    def _records(self, state_name: str, state_handle: str, act: dict | None, item: dict) -> list[dict]:
        """One record for each file of *item*, or one that says it has none."""
        def field(name: str) -> str | None:
            return dspace_rest.first(item, f"dc.identifier.{name}")

        about = act or item
        kind = INSTRUMENT_TYPES.get(field("collection") or "")
        title = item["name"]
        act_title = act["name"] if act else title if kind == "act" else field("act_name")
        dates = ("dc.date.enact_date", "dc.date.issued") if kind == "act" else ("dc.date.issued", "dc.date")
        base = {
            "kind": "indiacode_instrument",
            "record_type": "indiacode_instrument",
            "source": "indiacode.gov.in",
            "state": state_name,
            "state_handle": state_handle,
            "act_handle": _own_handle(act) if act else None,
            "item_handle": _own_handle(item),
            "act_id": dspace_rest.first(about, "dc.identifier.givenid") if act else None,
            "act_no": field("act_number"),
            "act_year": dspace_rest.first(item, "dc.date.act_year"),
            "short_title": act_title,
            "department": field("department_name"),
            "act_type": None,
            "location": None,
            "instrument_type": kind,
            "is_amendment": kind == "act_amendment" or (
                kind != "act" and bool(_AMENDMENT_RE.search(title or ""))),
            "repealed": {"true": True, "false": False}.get(field("repealed") or ""),
            "instrument_date": next(filter(None, (dspace_rest.first(item, d) for d in dates)), None),
            "description": title,
            "description_hi": None,
            "actid": field("act_id"),
            "dest": None,
            "probed_at": _now_iso(),
        }
        key = f"INDIACODE|{state_handle}|{_own_handle(item)}|{kind or 'other'}"
        found = dspace_rest.files(item)
        if not found:
            return [{"key": f"{key}|-", **base, "lang": None, "filename": None,
                     "source_url": None, "status": "no_pdf_found"}]
        return [
            {"key": f"{key}|{file['uuid']}", **base, "lang": lang, "filename": file["name"],
             "source_url": file["url"], "source_md5": file["md5"], "status": "pending"}
            for file, lang in zip(found, file_languages([f["name"] for f in found]))
        ]

    def probe_act(self, state_name: str, state_handle: str, item_handle: str) -> list[dict]:
        """One record for each file of one Act and of everything made under it."""
        act = next(self._api.search(f'handle:"{HANDLE_PREFIX}/{item_handle}"', with_files=True), None)
        if act is None:
            raise LookupError(f"India Code has no item {HANDLE_PREFIX}/{item_handle}")
        records = self._records(state_name, state_handle, act, act)
        key = dspace_rest.first(act, "dc.identifier.act_id")
        if key:
            for item in self._api.search(f'+dc.identifier.act_id:"{key}" {_NOT_SECTIONS}', with_files=True,
                                         scope=self._scope(state_handle), page_size=self.rpp):
                if item["uuid"] != act["uuid"]:
                    records += self._records(state_name, state_handle, act, item)
        return records

    def _whole_state(self, state_name: str, state_handle: str) -> Iterator[list[dict]]:
        """The records of each Act, then those that name no Act the site lists."""
        items = list(self._api.search(_NOT_SECTIONS, scope=self._scope(state_handle),
                                      with_files=True, page_size=self.rpp))
        acts = {i["uuid"]: i for i in items if dspace_rest.first(i, "dc.identifier.collection") == "ACT"}
        by_key: dict[str, dict] = {}
        for act in acts.values():
            by_key.setdefault(dspace_rest.first(act, "dc.identifier.act_id") or "", act)
        by_key.pop("", None)
        under: dict[str, list[dict]] = {}
        for item in items:
            if item["uuid"] not in acts:
                parent = by_key.get(dspace_rest.first(item, "dc.identifier.act_id") or "")
                under.setdefault(parent["uuid"] if parent else "", []).append(item)
        for uuid, act in acts.items():
            yield [r for item in [act, *under.get(uuid, [])]
                   for r in self._records(state_name, state_handle, act, item)]
        if under.get(""):
            yield [r for item in under[""] for r in self._records(state_name, state_handle, None, item)]

    def download_instrument(self, record: dict) -> dict:
        """Download one instrument's PDF and patch ``dest``/``status``/``sha256`` in place."""
        if not record.get("source_url"):
            return record
        # The key ends in the file's own id. Two items under one Act can both hold "8.pdf".
        file_id = record["key"].rsplit("|", 1)[-1][:8]
        name = safe_filename_segment(record["filename"])[-80:]
        dest = (
            self.out_dir
            / "pdfs"
            / safe_filename_segment(record["state"])
            / str(record["act_handle"] or "no-act")
            / safe_filename_segment(f"{record['instrument_type']}_{record['item_handle']}_{file_id}_{name}")
        )
        if (dest.exists() and dest.stat().st_size > 0
                and not is_web_page(dest.read_bytes())):
            record["dest"] = str(dest.relative_to(self.out_dir))
            record["status"] = "skipped_exists"
            record["sha256"] = hashlib.sha256(dest.read_bytes()).hexdigest()
            return record
        try:
            body = get_capped(self.session, record["source_url"], timeout=120)
            refuse_web_page(body, record["source_url"])
            if dest.suffix.lower() == ".pdf" and not verify_pdf(body):
                raise ValueError(f"{record['source_url']}: not a whole PDF, {len(body)} bytes")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            record["dest"] = str(dest.relative_to(self.out_dir))
            record["status"] = "downloaded"
            record["sha256"] = hashlib.sha256(body).hexdigest()
            if self.sleep:
                time.sleep(self.sleep)
        except Exception as exc:  # noqa: BLE001
            record["status"] = "fetch_error"
            record["error"] = str(exc)[:500]
        return record

    def _status_record(self, state_name: str, state_handle: str | None, *, fetch_status: str, error: str | None = None) -> dict:
        now = _now_iso()
        rec = {
            "key": f"INDIACODE|{state_handle or 'UNKNOWN'}|_{fetch_status}",
            "kind": "indiacode_instrument",
            "record_type": "indiacode_instrument",
            "source": "indiacode.gov.in",
            "state": state_name,
            "state_handle": state_handle,
            "status": fetch_status,
            "probed_at": now,
        }
        if error:
            rec["error"] = error[:500]
        return rec

    def probe_states(
        self,
        states: list[str],
        *,
        download: bool = True,
        dry_run: bool = False,
        max_acts: int | None = None,
        query_re: re.Pattern | None = None,
        exclude_re: re.Pattern | None = None,
        known_handles: dict[str, str] | None = None,
        classify_availability: bool = False,
    ) -> list[dict]:
        known_handles = known_handles or {}
        out: list[dict] = []
        for state_name in states:
            state_handle = STATE_HANDLES.get(state_name)
            if not state_handle:
                rec = self._status_record(state_name, None, fetch_status="unknown_state")
                self.append_manifest(rec)
                out.append(rec)
                continue
            if dry_run:
                rec = self._status_record(state_name, state_handle, fetch_status="dry_run")
                out.append(rec)
                continue

            seen = self.load_seen()
            acts_done = 0
            try:
                handle_for_state = known_handles.get(state_name)
                item_handles: list[str] | None = None
                if handle_for_state:
                    item_handles = [handle_for_state]
                elif query_re or exclude_re or max_acts is not None or classify_availability:
                    item_handles = list(self.iter_act_handles(state_handle, query_re, exclude_re))

                if classify_availability and not item_handles:
                    rec = self._status_record(state_name, state_handle, fetch_status="absent")
                    self.append_manifest(rec)
                    out.append(rec)

                state_has_principal = False
                # One listing of a whole state costs less than two requests for each Act.
                groups = (self._whole_state(state_name, state_handle) if item_handles is None
                          else (self.probe_act(state_name, state_handle, h) for h in item_handles))

                for records in groups:
                    if classify_availability:
                        act_record = next((r for r in records if r["instrument_type"] == "act"), None)
                        if act_record:
                            desc = act_record.get("description") or ""
                            if not _AMENDMENT_RE.search(desc):
                                state_has_principal = True

                    for rec in records:
                        old_status = seen.get(rec["key"])
                        will_download = download and bool(rec.get("source_url"))
                        if old_status in self._TERMINAL_STATUSES:
                            continue  # already fully done, nothing this run can add
                        if old_status is not None and not will_download:
                            continue  # already recorded and this run adds nothing new
                        if will_download:
                            self.download_instrument(rec)
                        seen[rec["key"]] = rec["status"]
                        self.append_manifest(rec)
                        out.append(rec)

                    acts_done += 1
                    if max_acts is not None and acts_done >= max_acts:
                        break

                if classify_availability and item_handles:
                    status = "principal_present" if state_has_principal else "amendment_only"
                    rec = self._status_record(state_name, state_handle, fetch_status=status)
                    self.append_manifest(rec)
                    out.append(rec)

            except Exception as exc:  # noqa: BLE001
                rec = self._status_record(state_name, state_handle, fetch_status="fetch_error", error=str(exc))
                self.append_manifest(rec)
                out.append(rec)
        return out
