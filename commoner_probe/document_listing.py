# SPDX-License-Identifier: MIT
"""List and save the documents of a government web page, whatever their subject.

Two layouts cover most ministry sites. The newer one is the shared government design,
which runs on Drupal: one card for each document, with its title and its date. The
older one is a table with a row for each document. This module reads both, and follows
the "next page" link until there is none.

Checked on 2026-12-29 against ``dea.gov.in/reports-external-debt``, which holds the
Finance Ministry's external debt reports on nine pages.

**One address can hold a new report every year.** That page serves its newest yearly
report as ``IED.pdf``. So the date that the page prints is part of a record's key and
of the file's name, and a new edition does not replace an old one.

**A title can carry the wrong file.** On the same page, three titles from 2006 and 2007
give one report, for December 2005. The title for 2009-10 gives the report for 2011-12.
Compare the ``sha256`` values, and read the first page before you trust a title.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from collections.abc import Iterator
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from .base import append_jsonl, safe_filename_segment
from .http_client import MAX_RESPONSE_BYTES, get_capped_response, make_session, refuse_web_page
from .ministry_pdf_index import parse_document_table
from .runlog import RunLog
from .wayback_recover import verify_pdf

MAX_PAGES = 100

_CARD_START = re.compile(r'(?=<div class="documentRecordTitle">)', re.IGNORECASE)
_CARD_TITLE = re.compile(r'<div class="documentRecordTitle">(.*?)</div>', re.IGNORECASE | re.DOTALL)
_CARD_DATE = re.compile(r'<div class="[^"]*\bdocDate\b[^"]*">\s*(\d{2})[./-](\d{2})[./-](\d{4})', re.IGNORECASE)
_CHARSET = re.compile(r"charset=[\"']?([\w-]+)", re.I)
_LINK = re.compile(r"<a\b[^>]*>", re.IGNORECASE)
_HREF = re.compile(r'\bhref="([^"]+)"', re.IGNORECASE)
_VIEW = re.compile(r'\bclass="[^"]*\bviewBtn\b', re.IGNORECASE)
_NEXT = re.compile(r'\brel="next"|\bclass="[^"]*\bnext\b', re.IGNORECASE)


def documents(html: str, page_url: str) -> list[dict[str, Any]]:
    """Every document on one page: ``title``, ``url`` and ``published``.

    ``url`` is None for a card that names a document and links to no file.
    ``published`` is the ISO date that a card prints. A table gives None, because its
    columns differ from site to site. A table gives its PDF files alone.
    """
    if not _CARD_TITLE.search(html):
        return [{"title": row["title"], "url": row["url"], "published": None}
                for row in parse_document_table(html, page_url)]
    found: dict[tuple[str, str | None], dict[str, Any]] = {}
    for card in _CARD_START.split(html)[1:]:
        title = " ".join(unescape(re.sub(r"<[^>]+>", " ", _CARD_TITLE.search(card)[1])).split())
        date = _CARD_DATE.search(card)
        links = [urljoin(page_url, unescape(href[1])) for tag in _LINK.findall(card)
                 if _VIEW.search(tag) and (href := _HREF.search(tag))]
        for url in links or [None]:
            row = {"title": title or None, "url": url,
                   "published": f"{date[3]}-{date[2]}-{date[1]}" if date else None}
            found.setdefault((url or title, row["published"]), row)
    return list(found.values())


def next_page(html: str, page_url: str, listing_url: str) -> str | None:
    """The address behind the "next page" link, when it stays inside the same listing."""
    listing = urlparse(listing_url)
    for tag in _LINK.findall(html):
        if _NEXT.search(tag) and (href := _HREF.search(tag)):
            url = urljoin(page_url, unescape(href[1]))
            part = urlparse(url)
            if part.netloc == listing.netloc and part.path.startswith(listing.path.rstrip("/")):
                return url
    return None


def is_whole(body: bytes, name: str, stated: str) -> bool:
    """False for a PDF, Office or zip file that is cut short, or is something else.

    The bytes decide the type. Only when they name none does the file's name or the
    *stated* content type decide. A file of another type is not checked.
    """
    if body.startswith(b"%PDF-"):
        return verify_pdf(body)
    if body.startswith(b"PK\x03\x04"):  # .xlsx and .docx files are zip files, with an index at the end
        return zipfile.is_zipfile(io.BytesIO(body))
    if body.startswith(b"\xd0\xcf\x11\xe0"):  # an older Office file, or a newer one with a password
        return True
    return not (name.lower().endswith((".pdf", ".xlsx", ".docx", ".pptx", ".zip"))
                or re.search(r"/pdf|/zip|openxmlformats", stated, re.IGNORECASE))


class DocumentListingProbe:
    """Record the documents of one listing, and save them if asked."""

    def __init__(self, out_dir: Path, url: str, *, max_bytes: int = MAX_RESPONSE_BYTES, sleep: float = 2.0) -> None:
        if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
            raise ValueError(f"{url!r} is not a web address")
        self.out_dir = out_dir
        self.url = url
        self.max_bytes = max_bytes
        self.sleep = sleep
        self.manifest = out_dir / "manifest.jsonl"
        self.runlog = RunLog(out_dir)
        self.session = make_session(rate_limit_sec=sleep)

    def _seen(self) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        if self.manifest.exists():
            for line in self.manifest.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("kind") == "listed_document":
                    rows[row["key"]] = row
        return rows

    def probe(self, *, match: str | None = None, download: bool = False,
              dry_run: bool = False) -> Iterator[dict[str, Any]]:
        """Yield each new or changed record as it is written.

        *match* keeps the documents whose title fits this pattern. A saved file whose
        sha256 is still right is not fetched again.
        """
        wanted = re.compile(match, re.IGNORECASE) if match else None
        run_id = self.runlog.start(
            kind="listed_document", topic_name="", topic_path=None,
            scope={"url": self.url, "match": match, "download": download, "dry_run": dry_run})
        seen = self._seen()
        added = 0
        try:
            for page_url, document in self._walk():
                if wanted and not wanted.search(document["title"] or ""):
                    continue
                row = self._row(document, page_url, run_id)
                prior = seen.get(row["key"])
                if dry_run:
                    row["status"] = "dry_run"
                elif row["status"] == "listed":
                    self._save(row, prior, download=download)
                self.runlog.record_bucket(url=row["url"], error=row.get("error"))
                if prior and _same(prior, row):
                    continue
                if not dry_run:
                    self.out_dir.mkdir(parents=True, exist_ok=True)
                    append_jsonl(self.manifest, row)
                seen[row["key"]] = row
                added += 1
                yield row
        finally:
            if not dry_run:
                self.runlog.finish(added=added)

    def _walk(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Each document with its page. A page that fails, or holds none, ends the run as an error."""
        page: str | None = self.url
        listing = None
        visited: set[str] = set()
        while page and page not in visited:
            try:
                if len(visited) == MAX_PAGES:
                    raise ValueError(f"the listing has more than {MAX_PAGES} pages")
                visited.add(page)
                response, body = get_capped_response(
                    self.session, page, timeout=60, max_bytes=self.max_bytes, refuse_challenges=True)
                response.raise_for_status()
                stated = _CHARSET.search(response.headers.get("Content-Type") or "")
                html = body.decode(stated[1] if stated else "utf-8", errors="replace")
                here = response.url or page  # after a redirect, links are read against the new address
                listing = listing or here
                found = documents(html, here)
                if not found:
                    raise LookupError(f"{page}: no list of documents that this command can read")
            except Exception as exc:
                self.runlog.record_bucket(url=page, error=f"{type(exc).__name__}: {exc}"[:500])
                raise
            for document in found:
                yield here, document
            page = next_page(html, here, listing)

    def _row(self, document: dict[str, Any], page_url: str, run_id: str) -> dict[str, Any]:
        name = document["url"] or document["title"]
        return {
            "key": f"DOCUMENT|{name}|{document['published'] or 'undated'}",
            "run_id": run_id,
            "kind": "listed_document",
            "record_type": "listed_document",
            "source": self.url,
            "page": page_url,
            "title": document["title"],
            "published": document["published"],
            "url": document["url"],
            "status": "listed" if document["url"] else "no_file",
            "path": None,
            "bytes": None,
            "sha256": None,
            "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def _save(self, row: dict[str, Any], prior: dict[str, Any] | None, *, download: bool) -> None:
        if prior and prior.get("path"):
            saved = self.out_dir / prior["path"]
            if saved.is_file() and hashlib.sha256(saved.read_bytes()).hexdigest() == prior["sha256"]:
                row.update({k: prior[k] for k in ("status", "path", "bytes", "sha256")})
                return
        if not download:
            return
        name = safe_filename_segment(unquote(urlparse(row["url"]).path).rsplit("/", 1)[-1])[-120:]
        tag = hashlib.sha256(row["url"].encode()).hexdigest()[:8]  # two folders can hold one name
        dest = self.out_dir / "files" / f"{row['published'] or 'undated'}_{tag}_{name}"
        try:
            response, body = get_capped_response(
                self.session, row["url"], timeout=300, max_bytes=self.max_bytes, refuse_challenges=True)
            response.raise_for_status()
            refuse_web_page(body, row["url"])
            if not is_whole(body, name, response.headers.get("Content-Type") or ""):
                raise ValueError(f"{row['url']}: the file is cut short, or is not what the site says it is")
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            part.write_bytes(body)
            os.replace(part, dest)
            row.update(status="downloaded", path=dest.relative_to(self.out_dir).as_posix(),
                       bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
            if self.sleep:
                time.sleep(self.sleep)
        except Exception as exc:  # noqa: BLE001 - one file must not stop the others
            row.update(status="error", error=f"{type(exc).__name__}: {exc}"[:500])


def _same(prior: dict[str, Any], row: dict[str, Any]) -> bool:
    changing = {"run_id", "probed_at", "page"}  # a new document moves the older ones to a later page
    return {k: v for k, v in prior.items() if k not in changing} == {
        k: v for k, v in row.items() if k not in changing}
