# SPDX-License-Identifier: MIT
"""Hexagonal domain port and supervised runner for state treasury IFMS portals."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol, runtime_checkable

from .awc import write_sha256_manifest
from .http_client import make_session
from .supervisor import (
    CircuitBreaker,
    PolitePacer,
    SourceStalled,
    Supervisor,
    Task,
    TaskStore,
    validate_final_outputs,
)


@dataclass(frozen=True)
class TreasuryRecord:
    """Canonical cross-state treasury allocation and expenditure record."""

    state: str
    record_id: str
    fin_year: str
    grant_or_hod: str
    department: str
    major_head: str = ""
    minor_head: str = ""
    object_head: str = ""
    object_name: str = ""
    hoa: str = ""
    ddo_code: str = ""
    ddo_name: str = ""
    budget_inr: float | None = None
    allotment_inr: float | None = None
    expenditure_inr: float | None = None
    balance_inr: float | None = None
    utilization_pct: float | None = None
    source_url: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize canonical fields and adapter-specific extras to a JSON dict."""
        return {
            "state": self.state,
            "record_id": self.record_id,
            "fin_year": self.fin_year,
            "grant_or_hod": self.grant_or_hod,
            "department": self.department,
            "major_head": self.major_head,
            "minor_head": self.minor_head,
            "object_head": self.object_head,
            "object_name": self.object_name,
            "hoa": self.hoa,
            "ddo_code": self.ddo_code,
            "ddo_name": self.ddo_name,
            "budget_inr": self.budget_inr,
            "allotment_inr": self.allotment_inr,
            "expenditure_inr": self.expenditure_inr,
            "balance_inr": self.balance_inr,
            "utilization_pct": self.utilization_pct,
            "source_url": self.source_url,
            "extras": dict(self.extras),
        }


@runtime_checkable
class TreasuryAdapter(Protocol):
    """Port implemented by each state treasury or IFMS portal adapter."""

    state: str
    source_url: str

    def seed_tasks(self, session: Any, *, fin_years: Iterable[str] | None = None) -> list[Task]:
        """Return deterministic supervised ``Task`` objects for the crawl."""

    def fetch_task(
        self,
        session: Any,
        task: Task,
        *,
        pacer: PolitePacer | None = None,
    ) -> list[TreasuryRecord]:
        """Execute one leased ``Task`` using the injected HTTP session."""


class _TreasuryFetcher:
    def __init__(
        self,
        *,
        adapter: TreasuryAdapter,
        session_factory: Callable[[], Any],
        pacer: PolitePacer,
        breaker: CircuitBreaker,
    ) -> None:
        self._adapter = adapter
        self._session_factory = session_factory
        self._session: Any | None = None
        self._pacer = pacer
        self._breaker = breaker
        self._rows = 0

    def _get_session(self) -> Any:
        if self._session is None:
            self._session = self._session_factory()
        return self._session

    def records(self, task: Task, pacer: Any) -> Iterable[dict[str, Any]]:  # noqa: ARG002
        try:
            items = self._adapter.fetch_task(self._get_session(), task, pacer=self._pacer)
        except Exception as exc:
            self._session = None
            self._pacer.backoff_on_error()
            # Raises CircuitBreakerTripped at the threshold. The supervisor
            # shares this breaker and handles the stall.
            self._breaker.record_failure(exc)
            raise
        self._breaker.record_success()
        rows = [item.to_dict() for item in items]
        self._rows += len(rows)
        return rows

    def counters(self) -> dict[str, float]:
        return {"rows": float(self._rows)}


def run_treasury_harvest(
    adapter: TreasuryAdapter,
    out_dir: Path,
    *,
    fin_years: Iterable[str] | None = None,
    workers: int = 2,
    rate_limit_sec: float = 0.5,
    lease_seconds: float = 1800.0,
    circuit_breaker_threshold: int = 12,
    cooldown_seconds: float = 600.0,
    stall_limit_seconds: float = 0.0,
    verify_tls: bool = True,
    legacy_tls: bool = False,
    session_factory: Callable[[], Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run any ``TreasuryAdapter`` through SQLite leases, atomic gzipped JSONL, and manifest.

    A stall stops the run at once by default and refunds the attempts it cost.
    Set ``stall_limit_seconds`` to wait it out instead.
    """
    out_dir = Path(out_dir)
    slices_dir = out_dir / "slices"
    out_dir.mkdir(parents=True, exist_ok=True)
    slices_dir.mkdir(parents=True, exist_ok=True)

    def _default_session() -> Any:
        return make_session(rate_limit_sec=0.0, verify=verify_tls, legacy_tls=legacy_tls)

    factory = session_factory or _default_session
    tasks = adapter.seed_tasks(factory(), fin_years=fin_years)

    store = TaskStore(out_dir / "tasks.sqlite")
    store.seed(tasks)
    breaker = CircuitBreaker(threshold=circuit_breaker_threshold, exit_code=2)

    sup = Supervisor(
        store=store,
        output_root=slices_dir,
        fetcher_factory=lambda _owner: _TreasuryFetcher(
            adapter=adapter,
            session_factory=factory,
            pacer=PolitePacer(base_rate=rate_limit_sec),
            breaker=breaker,
        ),
        workers=workers,
        pace_seconds=rate_limit_sec,
        lease_seconds=lease_seconds,
        breaker=breaker,
        cooldown_seconds=cooldown_seconds,
        stall_limit_seconds=stall_limit_seconds,
        log=log,
    )
    tripped = False
    try:
        summary = sup.run()
    except SourceStalled as stalled:
        summary = stalled.summary
        tripped = True
    validation = validate_final_outputs(slices_dir, id_field="record_id")
    manifest_path = write_sha256_manifest(out_dir, subdir="slices")
    return {
        "summary": summary,
        "validation": validation,
        "manifest_path": manifest_path,
        "circuit_breaker_tripped": tripped,
    }
