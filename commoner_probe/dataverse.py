# SPDX-License-Identifier: MIT
"""Fetch the files of one dataset from a Dataverse repository, and prove each one.

Harvard Dataverse runs the software, and so do many universities. One request gives
the whole dataset: ``GET /api/datasets/:persistentId/?persistentId=<doi>``.

**The checksum of a table is not the checksum of the file you get.** Dataverse turns
an uploaded CSV, Stata or SPSS file into its own tab-separated copy, and serves that
copy by default. The stated MD5 is still that of the upload. On 2026-12-29 a file with
``filesize`` 75,595 and MD5 ``4281acb4...`` arrived as 75,595 bytes with another MD5.
``?format=original`` gave 69,077 bytes with the stated one. So this module asks for the
original of every table.

**A bot check can answer in place of the API.** Harvard's front door sometimes returns
an empty HTTP 202. That is an error here, never an empty dataset. The answer can depend
on the country that you ask from.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .base import append_jsonl, safe_filename_segment
from .http_client import (
    MAX_RESPONSE_BYTES,
    _uncached,
    get_capped_response,
    iter_capped,
    make_session,
    refuse_challenge,
)
from .runlog import RunLog

DEFAULT_HOST = "dataverse.harvard.edu"
_DOI_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\d{4,9}/[^\s?#]+)", re.IGNORECASE)
_HOST_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE)


def normal_doi(value: str) -> str:
    """``doi:10.7910/DVN/VCIN8G`` from any usual way to write it."""
    match = _DOI_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"{value!r} is not a DOI such as doi:10.7910/DVN/VCIN8G")
    return f"doi:{match[1]}"


def dataset(session: Any, doi: str, *, host: str = DEFAULT_HOST) -> dict[str, Any]:
    """The dataset's record as the API gives it, with its latest published version."""
    url = f"https://{host}/api/datasets/:persistentId/?persistentId={quote(normal_doi(doi), safe=':/')}"
    with _uncached(session):
        _, body = get_capped_response(session, url, timeout=120, refuse_challenges=True)
    answer = json.loads(body)
    if answer.get("status") != "OK":
        raise ValueError(f"{url}: {answer.get('message') or answer.get('status')}")
    return answer["data"]


def files(record: dict[str, Any], *, host: str = DEFAULT_HOST) -> list[dict[str, Any]]:
    """The files of a dataset: what to ask for, and the size and checksum to expect."""
    found = []
    for entry in record["latestVersion"]["files"]:
        data = entry["dataFile"]
        table = bool(data.get("tabularData"))
        checksum = data.get("checksum") or {"type": "MD5", "value": data.get("md5")}
        url = f"https://{host}/api/access/datafile/{int(data['id'])}"
        found.append({
            "file_id": int(data["id"]),
            "name": (data.get("originalFileName") if table else None) or entry.get("label") or data["filename"],
            "directory": entry.get("directoryLabel"),
            "content_type": (data.get("originalFileFormat") if table else None) or data.get("contentType"),
            "bytes": data.get("originalFileSize") if table else data.get("filesize"),
            "checksum_type": checksum["type"] if checksum.get("value") else None,
            "checksum": checksum.get("value"),
            "restricted": bool(entry.get("restricted")),
            "url": f"{url}?format=original" if table else url,
        })
    return found


class DataverseProbe:
    """Record the files of one dataset, and save the ones that are asked for."""

    def __init__(self, out_dir: Path, doi: str, *, host: str = DEFAULT_HOST,
                 max_bytes: int = MAX_RESPONSE_BYTES, sleep: float = 1.0) -> None:
        if not _HOST_RE.fullmatch(host):
            raise ValueError(f"{host!r} is not a host name such as {DEFAULT_HOST}")
        self.out_dir = out_dir
        self.doi = normal_doi(doi)
        self.host = host.lower()
        self.max_bytes = max_bytes
        self.sleep = sleep
        self.manifest = out_dir / "manifest.jsonl"
        self.runlog = RunLog(out_dir)
        self.session = make_session()

    def _seen(self) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        if self.manifest.exists():
            for line in self.manifest.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("kind") == "dataverse_file":
                    rows[row["key"]] = row
        return rows

    def probe(self, names: Sequence[str] | None = None, *, download: bool = False, force: bool = False,
              dry_run: bool = False) -> Iterator[dict[str, Any]]:
        """Yield each new or changed record as it is written.

        *names* limits the run to these files, by name or by id. A file on disk whose
        checksum still matches is not fetched again, unless *force* is true.
        """
        run_id = self.runlog.start(
            kind="dataverse_file", topic_name="", topic_path=None,
            scope={"host": self.host, "doi": self.doi, "files": list(names or []),
                   "download": download, "dry_run": dry_run})
        added = 0
        try:
            try:
                record = dataset(self.session, self.doi, host=self.host)
                chosen = _choose(files(record, host=self.host), names)
            except Exception as exc:
                self.runlog.record_bucket(doi=self.doi, error=f"{type(exc).__name__}: {exc}"[:500])
                raise
            seen = self._seen()
            shared = self._dataset_fields(record, run_id)
            for file in chosen:
                row = {"key": f"DATAVERSE|{self.host}|{self.doi}|{file['file_id']}", **shared, **file,
                       "status": "restricted" if file["restricted"] else "listed",
                       "path": None, "sha256": None, "verified_by": None}
                prior = seen.get(row["key"])
                if dry_run:
                    row["status"] = "dry_run"
                elif download and not file["restricted"]:
                    self._save(row, force=force)
                elif prior and self._is_whole(self.out_dir / (prior["path"] or ""), file):
                    row.update({k: prior[k] for k in ("status", "path", "sha256", "verified_by")})
                self.runlog.record_bucket(file_id=file["file_id"], error=row.get("error"))
                if prior and not force and _same(prior, row):
                    continue
                if not dry_run:
                    self.out_dir.mkdir(parents=True, exist_ok=True)
                    append_jsonl(self.manifest, row)
                added += 1
                yield row
        finally:
            if not dry_run:
                self.runlog.finish(added=added)

    def _dataset_fields(self, record: dict[str, Any], run_id: str) -> dict[str, Any]:
        version = record["latestVersion"]
        citation = ((version.get("metadataBlocks") or {}).get("citation") or {}).get("fields") or []
        licence = version.get("license")
        licence = licence if isinstance(licence, dict) else {"name": licence}  # older servers give a name
        return {
            "run_id": run_id,
            "kind": "dataverse_file",
            "record_type": "dataverse_file",
            "source": f"https://{self.host}/dataset.xhtml?persistentId={self.doi}",
            "host": self.host,
            "doi": self.doi,
            "dataset_title": next((f["value"] for f in citation if f.get("typeName") == "title"), None),
            "dataset_version": f"{version['versionNumber']}.{version['versionMinorNumber']}",
            "released_at": version.get("releaseTime"),
            "license": licence.get("name"),
            "license_url": licence.get("uri"),
            "terms_of_use": version.get("termsOfUse"),
            "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def _save(self, row: dict[str, Any], *, force: bool) -> None:
        # Two files of one dataset can share a name in two folders, so the id comes first.
        dest = (self.out_dir / "files" / safe_filename_segment(self.doi.removeprefix("doi:"))
                / f"{row['file_id']}_{safe_filename_segment(row['name'])[-120:]}")
        try:
            if force or not self._is_whole(dest, row):
                self._fetch(row, dest)
                if self.sleep:
                    time.sleep(self.sleep)
            row.update(status="downloaded", path=dest.relative_to(self.out_dir).as_posix(),
                       sha256=_digest(dest, "sha256"), verified_by=row["checksum_type"] or "size")
        except Exception as exc:  # noqa: BLE001 - one file must not stop the others
            row.update(status="error", error=f"{type(exc).__name__}: {exc}"[:500])

    def _fetch(self, row: dict[str, Any], dest: Path) -> None:
        if row["bytes"] and row["bytes"] > self.max_bytes:
            raise ValueError(f"the file has {row['bytes']} bytes, and the limit is {self.max_bytes}. "
                             "Raise the limit with --max-bytes")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            # An HTTP cache reads the whole body first, so the limit would come too late.
            with _uncached(self.session):
                response = self.session.get(row["url"], stream=True, timeout=300)
                try:
                    response.raise_for_status()
                    refuse_challenge(response, row["url"])
                    with part.open("wb") as handle:
                        for chunk in iter_capped(response, max_bytes=self.max_bytes, chunk_size=1 << 20):
                            handle.write(chunk)
                finally:
                    response.close()
            if problem := _problem(part, row):
                raise ValueError(f"{row['url']}: {problem}")
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def _is_whole(path: Path, file: dict[str, Any]) -> bool:
        return path.is_file() and _problem(path, file) is None


def _choose(found: list[dict[str, Any]], names: Sequence[str] | None) -> list[dict[str, Any]]:
    if not names:
        return found
    unknown = [n for n in names if not any(n in (f["name"], str(f["file_id"])) for f in found)]
    if unknown:
        raise ValueError(f"no such file in this dataset: {', '.join(unknown)}. "
                         f"It has: {', '.join(f['name'] for f in found)}")
    return [f for f in found if f["name"] in names or str(f["file_id"]) in names]


def _digest(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _problem(path: Path, file: dict[str, Any]) -> str | None:
    """Why the file at *path* is not the published one, or None."""
    size = path.stat().st_size
    if file["bytes"] is not None and size != file["bytes"]:
        return f"{size} bytes arrived, and the dataset states {file['bytes']}"
    if not size and file["bytes"] is None:
        return "an empty file arrived"
    if file["checksum"]:
        got = _digest(path, file["checksum_type"].lower().replace("-", ""))
        if got != file["checksum"].lower():
            return f"the {file['checksum_type']} is {got}, and the dataset states {file['checksum']}"
    return None


def _same(prior: dict[str, Any], row: dict[str, Any]) -> bool:
    changing = {"run_id", "probed_at"}
    return {k: v for k, v in prior.items() if k not in changing} == {
        k: v for k, v in row.items() if k not in changing}
