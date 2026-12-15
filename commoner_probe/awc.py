# SPDX-License-Identifier: MIT
"""Hexagonal domain port and supervised runner for state AWC portals."""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol, runtime_checkable

from .http_client import make_session
from .supervisor import (
    CircuitBreaker,
    CircuitBreakerTripped,
    PolitePacer,
    Supervisor,
    Task,
    TaskStore,
    validate_final_outputs,
)


@dataclass(frozen=True)
class AwcRecord:
    """Canonical cross-state Anganwadi centre record emitted by all AWC adapters."""

    state: str
    record_id: str
    awc_code: str
    awc_name: str
    district: str
    district_code: str
    project: str
    project_code: str
    sector: str
    sector_code: str
    lat: float | None = None
    lon: float | None = None
    source_url: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize canonical fields and adapter-specific extras to a JSON dict."""
        return {
            "state": self.state,
            "record_id": self.record_id,
            "awc_code": self.awc_code,
            "awc_name": self.awc_name,
            "district": self.district,
            "district_code": self.district_code,
            "project": self.project,
            "project_code": self.project_code,
            "sector": self.sector,
            "sector_code": self.sector_code,
            "lat": self.lat,
            "lon": self.lon,
            "source_url": self.source_url,
            "extras": dict(self.extras),
        }


@runtime_checkable
class AwcAdapter(Protocol):
    """Port implemented by each state AWC portal adapter."""

    state: str
    source_url: str

    def seed_tasks(self, session: Any, *, only_district: str | None = None) -> list[Task]:
        """Return deterministic supervised ``Task`` objects for the crawl."""

    def fetch_task(
        self,
        session: Any,
        task: Task,
        *,
        pacer: PolitePacer | None = None,
    ) -> list[AwcRecord]:
        """Execute one leased ``Task`` using the injected HTTP session."""


def write_sha256_manifest(out_dir: Path, *, subdir: str = "sectors") -> Path:
    """Atomically write ``MANIFEST.txt`` with SHA-256 digests over finalized outputs."""
    out_dir = Path(out_dir)
    target_dir = out_dir / subdir
    entries: list[str] = []
    if target_dir.is_dir():
        for gz_path in sorted(target_dir.rglob("*.jsonl.gz")):
            digest = hashlib.sha256()
            with gz_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            rel = gz_path.relative_to(out_dir).as_posix()
            entries.append(f"{digest.hexdigest()}  {rel}\n")
    manifest_path = out_dir / "MANIFEST.txt"
    part_path = out_dir / "MANIFEST.txt.part"
    part_path.write_text("".join(entries), encoding="utf-8")
    os.replace(part_path, manifest_path)
    return manifest_path


class _AwcFetcher:
    def __init__(
        self,
        *,
        adapter: AwcAdapter,
        session_factory: Callable[[], Any],
        pacer: PolitePacer,
        breaker: CircuitBreaker,
        breaker_lock: threading.Lock,
        abort_event: threading.Event,
    ) -> None:
        self._adapter = adapter
        self._session_factory = session_factory
        self._session: Any | None = None
        self._pacer = pacer
        self._breaker = breaker
        self._breaker_lock = breaker_lock
        self._abort_event = abort_event
        self._rows = 0

    def _get_session(self) -> Any:
        if self._session is None:
            self._session = self._session_factory()
        return self._session

    def records(self, task: Task, pacer: Any) -> Iterable[dict[str, Any]]:  # noqa: ARG002
        if self._abort_event.is_set():
            raise CircuitBreakerTripped(
                self._breaker.threshold,
                self._breaker.threshold,
                exit_code=self._breaker.exit_code,
            )
        try:
            items = self._adapter.fetch_task(self._get_session(), task, pacer=self._pacer)
        except Exception as exc:
            self._session = None
            self._pacer.backoff_on_error()
            with self._breaker_lock:
                try:
                    self._breaker.record_failure(exc)
                except CircuitBreakerTripped:
                    self._abort_event.set()
                    raise
            raise
        with self._breaker_lock:
            self._breaker.record_success()
        rows = [item.to_dict() for item in items]
        self._rows += len(rows)
        return rows

    def counters(self) -> dict[str, float]:
        return {"rows": float(self._rows)}


def run_awc_harvest(
    adapter: AwcAdapter,
    out_dir: Path,
    *,
    only_district: str | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    lease_seconds: float = 1800.0,
    circuit_breaker_threshold: int = 12,
    verify_tls: bool = True,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run any ``AwcAdapter`` through SQLite leases, atomic gzipped JSONL, and manifest."""
    out_dir = Path(out_dir)
    sectors_dir = out_dir / "sectors"
    out_dir.mkdir(parents=True, exist_ok=True)
    sectors_dir.mkdir(parents=True, exist_ok=True)

    def _default_session() -> Any:
        return make_session(rate_limit_sec=0.0, verify=verify_tls)

    factory = session_factory or _default_session
    tasks = adapter.seed_tasks(factory(), only_district=only_district)

    store = TaskStore(out_dir / "tasks.sqlite")
    store.seed(tasks)
    breaker = CircuitBreaker(threshold=circuit_breaker_threshold, exit_code=2)
    breaker_lock = threading.Lock()
    abort_event = threading.Event()

    sup = Supervisor(
        store=store,
        output_root=sectors_dir,
        fetcher_factory=lambda _owner: _AwcFetcher(
            adapter=adapter,
            session_factory=factory,
            pacer=PolitePacer(base_rate=rate_limit_sec),
            breaker=breaker,
            breaker_lock=breaker_lock,
            abort_event=abort_event,
        ),
        workers=workers,
        pace_seconds=rate_limit_sec,
        lease_seconds=lease_seconds,
        log=log,
    )
    summary = sup.run()
    validation = validate_final_outputs(sectors_dir, id_field="record_id")
    manifest_path = write_sha256_manifest(out_dir)
    return {
        "summary": summary,
        "validation": validation,
        "manifest_path": manifest_path,
        "circuit_breaker_tripped": abort_event.is_set(),
    }
