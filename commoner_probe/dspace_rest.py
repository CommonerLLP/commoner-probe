# SPDX-License-Identifier: MIT
"""Read a DSpace 7 or later repository through its REST API.

``dspace.py`` reads the HTML of older installs. DSpace 7 replaced those pages
with a JSON API under ``/server/api``, and every install speaks the same one.

Three traps, all seen on live government repositories:

1. **A listing must be sorted.** Without a sort, two pages can repeat one item
   and miss another. :meth:`DSpaceRest.search` sorts by the date an item was
   added, and raises when it did not see as many items as the server counted.
2. **A free-text query matches words, not a phrase.** Quote a value to match all
   of it: ``dc.title:"library act"``.
3. **The checksum may not match the download.** The server states an MD5 for each
   stored file. Some installs change a PDF as they send it, so its bytes differ on
   every request. The stated MD5 names the stored file. It does not test a download.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .base import safe_filename_segment
from .http_client import get_capped, is_saved_web_page, make_session, refuse_web_page
from .wayback_recover import verify_pdf

PAGE_SIZE = 100
#: Files asked for with each item. A longer list takes more requests.
FILES_PAGE = 100
# A page of 100 items with their files took 51 seconds on one install.
LIST_TIMEOUT = 180


class IncompleteListing(RuntimeError):
    """The server listed fewer or more items than it counted."""


def first(item: dict[str, Any], field: str) -> str | None:
    """The first value of one metadata field, or None."""
    values = (item.get("metadata") or {}).get(field) or []
    return values[0].get("value") if values else None


def files(item: dict[str, Any], bundle: str = "ORIGINAL") -> list[dict[str, Any]]:
    """The files of an item that :meth:`DSpaceRest.search` returned with files.

    Raises ``KeyError`` for an item listed without them, because "not asked for"
    is not "has none". Raises ``IncompleteListing`` when the server counted more
    files than the item holds here.
    """
    groups = _whole(item["_embedded"]["bundles"], "bundles")
    return [
        {
            "uuid": stream["uuid"],
            "name": stream["name"],
            "bytes": stream.get("sizeBytes"),
            "md5": (stream.get("checkSum") or {}).get("value"),
            "url": stream["_links"]["content"]["href"],
        }
        for group in groups
        if group["name"] == bundle
        for stream in _whole(group["_embedded"]["bitstreams"], "bitstreams")
    ]


def _whole(listing: dict[str, Any], name: str) -> list[dict[str, Any]]:
    found = listing["_embedded"][name]
    counted = (listing.get("page") or {}).get("totalElements", len(found))
    if len(found) < counted:
        raise IncompleteListing(f"the server counted {counted} {name} and listed {len(found)}")
    return found


class DSpaceRest:
    """A read-only client for one repository. *api_root* ends in ``/server/api``."""

    def __init__(self, api_root: str, *, session: Any = None, sleep: float = 1.0) -> None:
        self.api_root = api_root.rstrip("/")
        self.session = session or make_session()
        self.sleep = sleep

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        response = self.session.get(
            self.api_root + path, params=params, timeout=LIST_TIMEOUT,
            headers={"Accept": "application/json"})
        response.raise_for_status()
        if self.sleep:
            time.sleep(self.sleep)
        return response.json()

    def find(self, handle: str) -> dict[str, Any]:
        """The community, collection or item with this handle."""
        return self.get("/pid/find", id=handle)

    def _page(self, number: int, size: int, with_files: bool, query: dict[str, Any]) -> tuple[int, list[dict]]:
        if with_files:
            query = {**query, "embed": "bundles/bitstreams", "embed.size": f"bundles/bitstreams={FILES_PAGE}"}
        found = self.get("/discover/search/objects", dsoType="ITEM", size=size, page=number,
                         sort="dc.date.accessioned,ASC", **query)["_embedded"]["searchResult"]
        items = [o["_embedded"]["indexableObject"] for o in found["_embedded"]["objects"]]
        if with_files:
            for item in items:
                self._add_missing_files(item)
        return found["page"]["totalElements"], items

    def _add_missing_files(self, item: dict[str, Any]) -> None:
        """Read the rest of a file list that is longer than one page."""
        for group in item["_embedded"]["bundles"]["_embedded"]["bundles"]:
            listing = group["_embedded"]["bitstreams"]
            streams = listing["_embedded"]["bitstreams"]
            if len(streams) >= (listing.get("page") or {}).get("totalElements", 0):
                continue
            whole: dict[str, dict[str, Any]] = {}
            number, pages = 0, 1
            while number < pages:
                more = self.get(f"/core/bundles/{group['uuid']}/bitstreams", page=number, size=FILES_PAGE)
                whole.update({s["uuid"]: s for s in more["_embedded"]["bitstreams"]})
                pages = more["page"]["totalPages"]
                number += 1
            listing["_embedded"]["bitstreams"] = list(whole.values())

    def count(self, query: str = "", *, scope: str | None = None) -> int:
        """How many items match."""
        return self._page(0, 1, False, _terms(query, scope))[0]

    def search(
        self,
        query: str = "",
        *,
        scope: str | None = None,
        with_files: bool = False,
        page_size: int = PAGE_SIZE,
        max_items: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Every matching item, once each.

        *scope* is the UUID of a community or collection. Raises
        ``IncompleteListing`` at the end when items are missing. A caller that
        needs all of them must not treat what it has so far as complete.
        """
        terms = _terms(query, scope)
        seen: set[str] = set()
        number = 0
        while True:
            total, items = self._page(number, page_size, with_files, terms)
            for item in items:
                if item["uuid"] in seen:
                    continue
                seen.add(item["uuid"])
                yield item
                if max_items is not None and len(seen) >= max_items:
                    return
            number += 1
            if not items or number * page_size >= total:
                break
        if len(seen) != total:
            raise IncompleteListing(
                f"{self.api_root} counted {total} items and listed {len(seen)}. "
                "The repository may have changed during the walk. Run it again")


def _terms(query: str, scope: str | None) -> dict[str, str]:
    return {k: v for k, v in (("query", query), ("scope", scope)) if v}


class DSpaceRestProbe:
    """Record the items of one repository, and their files when asked."""

    #: Nothing is left to do for an item with one of these.
    _TERMINAL_STATUSES = frozenset({"downloaded", "no_files"})

    def __init__(self, out_dir: Path, base_url: str, portal_name: str, *, sleep: float = 1.0) -> None:
        if not re.fullmatch(r"[a-z0-9-]+", portal_name):
            raise ValueError("portal_name takes lowercase letters, digits and hyphens")
        self.out_dir = out_dir
        self.base_url = base_url.rstrip("/")
        self.portal_name = portal_name
        self.manifest = out_dir / "manifest.jsonl"
        self.api = DSpaceRest(f"{self.base_url}/server/api", sleep=sleep)

    def load_seen(self) -> dict[str, str]:
        """The last status of each item. One whose saved file is a web page is not done."""
        seen: dict[str, str] = {}
        if not self.manifest.exists():
            return seen
        with self.manifest.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("kind") != "dspace_rest_item":
                    continue
                bad = any(is_saved_web_page(self.out_dir / d["dest"]) and not _may_be_page(d["dest"])
                          for d in row.get("downloads") or [])
                seen[row["key"]] = "error" if bad else row["status"]
        return seen

    def _record(self, item: dict[str, Any]) -> dict[str, Any]:
        found = files(item)
        return {
            "key": f"DSPACE_REST|{self.portal_name}|{item['handle']}",
            "kind": "dspace_rest_item",
            "record_type": "dspace_rest_item",
            "source": self.base_url,
            "portal_name": self.portal_name,
            "handle": item["handle"],
            "uuid": item["uuid"],
            "title": item.get("name"),
            "issue_date": first(item, "dc.date.issued"),
            "type": first(item, "dc.type"),
            "metadata": {name: [v.get("value") for v in values]
                         for name, values in (item.get("metadata") or {}).items()},
            "files": found,
            "downloads": [],
            "status": "metadata_only" if found else "no_files",
            "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def _download(self, record: dict[str, Any]) -> None:
        folder = self.out_dir / "files" / safe_filename_segment(record["handle"])
        errors = []
        for file in record["files"]:
            # Two files of one item can share a name, so the name starts with an id.
            name = safe_filename_segment(file["name"])[-80:]
            dest = folder / f"{safe_filename_segment(file['uuid'])[:8]}_{name}"
            done = dest.is_file() and dest.stat().st_size > 0 and (
                _may_be_page(dest) or not is_saved_web_page(dest))
            try:
                if not done:
                    body = get_capped(self.api.session, file["url"], timeout=120)
                    if not body:
                        raise ValueError(f"{file['url']}: empty file")
                    if not _may_be_page(dest):
                        refuse_web_page(body, file["url"])
                    if dest.suffix.lower() == ".pdf" and not verify_pdf(body):
                        raise ValueError(f"{file['url']}: not a whole PDF, {len(body)} bytes")
                    folder.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(body)
                    if self.api.sleep:
                        time.sleep(self.api.sleep)
            except Exception as exc:  # noqa: BLE001 - one file must not stop the run
                errors.append(f"{type(exc).__name__}: {exc}")
                continue
            record["downloads"].append({
                "uuid": file["uuid"],
                "dest": dest.relative_to(self.out_dir).as_posix(),
                "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            })
        if errors:
            record["status"] = "error"  # the next run asks again
            record["error"] = ". ".join(errors)[:500]
        elif record["downloads"]:
            record["status"] = "downloaded"

    def probe(
        self,
        query: str = "",
        *,
        scope: str | None = None,
        download: bool = False,
        dry_run: bool = False,
        max_records: int | None = None,
        page_size: int = PAGE_SIZE,
    ) -> Iterator[dict[str, Any]]:
        """Yield each new record as it is written.

        *scope* is the UUID or the handle of a community or collection. A query or
        a scope is required, because one repository can hold a million items.
        """
        if not query and not scope:
            raise ValueError("give a query or a scope: a whole repository can hold a million items")
        if scope and "/" in scope:
            scope = self.api.find(scope)["uuid"]
        seen = self.load_seen()
        new = 0
        for item in self.api.search(query, scope=scope, with_files=True, page_size=page_size):
            record = self._record(item)
            prior = seen.get(record["key"])
            if prior in self._TERMINAL_STATUSES or (prior is not None and not download):
                continue
            if dry_run:
                record["status"] = "dry_run"
            else:
                if download:
                    self._download(record)
                self.out_dir.mkdir(parents=True, exist_ok=True)
                with self.manifest.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            yield record
            new += 1
            if max_records is not None and new >= max_records:
                return


def _may_be_page(path: str | Path) -> bool:
    return Path(path).suffix.lower() in (".htm", ".html")
