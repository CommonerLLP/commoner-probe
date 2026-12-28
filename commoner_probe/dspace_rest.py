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

import time
from collections.abc import Iterator
from typing import Any

from .http_client import make_session

PAGE_SIZE = 100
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
    is not "has none".
    """
    return [
        {
            "uuid": stream["uuid"],
            "name": stream["name"],
            "bytes": stream.get("sizeBytes"),
            "md5": (stream.get("checkSum") or {}).get("value"),
            "url": stream["_links"]["content"]["href"],
        }
        for group in item["_embedded"]["bundles"]["_embedded"]["bundles"]
        if group["name"] == bundle
        for stream in group["_embedded"]["bitstreams"]["_embedded"]["bitstreams"]
    ]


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
            query = {**query, "embed": "bundles/bitstreams"}
        found = self.get("/discover/search/objects", dsoType="ITEM", size=size, page=number,
                         sort="dc.date.accessioned,ASC", **query)["_embedded"]["searchResult"]
        items = [o["_embedded"]["indexableObject"] for o in found["_embedded"]["objects"]]
        return found["page"]["totalElements"], items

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
