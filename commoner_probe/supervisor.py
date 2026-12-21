"""Run an acquisition that outlives one process: threads, leases, atomic publish.

Any acquisition that runs for days meets the same three problems. The registry
it walks is too big to hold once per process. The run gets interrupted. And a
half-written output file looks exactly like a finished one.

**The measured case.** A payroll harvest needed 231,038 requests per financial
year — 115,519 centres times two roles — and nine years needed 2,079,342. The
runner loaded the whole 115,519-record registry inside every process. Two live
workers each held about 211 MiB RSS, almost all anonymous. A four-process probe
exceeded the host's memory and the kernel killed a Python process at 190,328
KiB RSS. **The probe recorded zero throttle errors: the portal was not the
constraint, the process model was.**

Six contracts, and the fifth is the one that bites.

1. Load the registry once. Run several stateful sessions as threads in one
   process.
2. Lease each task in SQLite under a unique owner. An interrupted task is
   resumable and a retry produces no duplicate final rows.
3. Stream each unit of work into a ``.part`` file.
4. Publish only after a fenced lease check, then one atomic rename.
5. **Read progress from the ledger and the finalized files alone. An active
   file is never completion evidence.** A status check that lists output files
   reports work as done while it is still being written.
6. **Wait out a source that stops answering, then carry on.** After a run of
   consecutive failures the workers stop claiming. One of them re-fetches a
   task the ledger already holds as complete. If that known-good task fails
   too, the source is at fault: the tasks get their attempts back, and the
   supervisor asks again after each cool-down. If it succeeds, the tasks are
   at fault and their failures stand. See :meth:`Supervisor._recover`.

**The supervisor knows nothing about any portal.** A :class:`Fetcher` receives
one task and one paced session and yields records. It owns its field mapping,
and it aborts when the source header changes. It reports its own request,
retry, response-time and throttle counters, because **a worker exit is not a
throttle signal** — a worker exits for many reasons, and backing off on an exit
means backing off against a bug.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

__all__ = [
    "Task", "Pacer", "PolitePacer", "CircuitBreaker", "CircuitBreakerTripped",
    "SourceStalled",
    "Fetcher", "TaskStore", "AtomicWriter", "Supervisor",
    "validate_final_outputs", "LeaseLost",
]

STATUSES = ("pending", "running", "complete", "failed")
IST = timezone(timedelta(hours=5, minutes=30))

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


class LeaseLost(RuntimeError):
    """A worker tried to publish a task another owner now holds."""


@dataclass(frozen=True)
class Task:
    """One unit of work, and whatever the adapter needs to perform it.

    ``key`` identifies the task for the whole life of the corpus, so it must be
    derived from the source and never from a position in a list. ``payload`` is
    free-form and belongs to the adapter: the supervisor stores it, hands it
    back, and never reads a field of it.
    """

    key: str
    payload: dict[str, Any] = field(default_factory=dict)


class Pacer:
    """One minimum interval between requests, inside one session.

    Per session, not per process. Three sessions paced at one second each make
    three requests a second, which is the point of running them together.
    """

    def __init__(self, interval_seconds: float) -> None:
        self.interval_seconds = interval_seconds
        self._last_request = 0.0

    def wait(self) -> None:
        delay = self.interval_seconds - (time.monotonic() - self._last_request)
        if delay > 0:
            time.sleep(delay)
        self._last_request = time.monotonic()


class CircuitBreakerTripped(RuntimeError):
    """Raised when consecutive failures reach the configured threshold."""

    def __init__(
        self,
        consecutive_errors: int,
        threshold: int,
        *,
        exit_code: int = 2,
        last_error: BaseException | None = None,
    ) -> None:
        self.consecutive_errors = consecutive_errors
        self.threshold = threshold
        self.exit_code = exit_code
        self.last_error = last_error
        msg = f"circuit breaker tripped after {consecutive_errors} consecutive errors"
        if last_error is not None:
            msg = f"{msg}: {last_error}"
        super().__init__(msg)


class SourceStalled(RuntimeError):
    """The source did not recover within the stall limit. The run is resumable.

    Raised, not returned. Unfinished tasks are ``pending`` and none of them is
    ``failed``, so a caller that checks only for failures would read a stalled
    run as a finished one.
    """

    def __init__(self, waited_seconds: float, summary: dict[str, int],
                 last_error: BaseException | None = None) -> None:
        self.waited_seconds = waited_seconds
        self.summary = summary
        self.last_error = last_error
        super().__init__(
            f"source stalled for {waited_seconds:.0f}s with "
            f"{summary.get('pending', 0)} task(s) pending: {last_error}")


class CircuitBreaker:
    """Track consecutive errors and abort when failures exceed threshold.

    Safe to share between worker threads.
    """

    def __init__(self, threshold: int = 12, *, exit_code: int = 2) -> None:
        if threshold < 1:
            raise ValueError("threshold must be at least 1")
        self.threshold = threshold
        self.exit_code = exit_code
        self.consecutive_errors = 0
        self._lock = threading.Lock()

    @property
    def tripped(self) -> bool:
        return self.consecutive_errors >= self.threshold

    def record_success(self) -> None:
        with self._lock:
            self.consecutive_errors = 0

    def record_failure(self, error: BaseException | None = None) -> int:
        with self._lock:
            self.consecutive_errors += 1
            count = self.consecutive_errors
        if count >= self.threshold:
            raise CircuitBreakerTripped(
                count,
                self.threshold,
                exit_code=self.exit_code,
                last_error=error,
            )
        return count


class PolitePacer(Pacer):
    """Pacer with jitter, RTT backoff, and optional IST night-window gating."""

    def __init__(
        self,
        base_rate: float = 0.6,
        *,
        max_backoff: float = 4.0,
        jitter_fraction: float = 0.2,
        slow_rtt_seconds: float = 3.0,
        fast_rtt_seconds: float = 1.5,
        night_only: bool = False,
        night_start_hour: int = 21,
        night_end_hour: int = 7,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] | None = None,
        rng: Callable[[float, float], float] = random.uniform,
    ) -> None:
        base = max(0.0, base_rate)
        super().__init__(base)
        self.base_rate = base
        self.current_rate = base
        self.max_backoff = max(base, max_backoff)
        self.jitter_fraction = max(0.0, jitter_fraction)
        self.slow_rtt_seconds = slow_rtt_seconds
        self.fast_rtt_seconds = fast_rtt_seconds
        self.night_only = night_only
        self.night_start_hour = night_start_hour
        self.night_end_hour = night_end_hour
        self._clock = clock
        self._sleeper = sleeper
        self._now_fn = now_fn or (lambda: datetime.now(IST))
        self._rng = rng
        self._last_request_at: float | None = None
        self.requests = 0

    def in_night_window(self, now: datetime | None = None) -> bool:
        dt = now or self._now_fn()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        else:
            dt = dt.astimezone(IST)
        hour = dt.hour
        if self.night_start_hour > self.night_end_hour:
            return hour >= self.night_start_hour or hour < self.night_end_hour
        return self.night_start_hour <= hour < self.night_end_hour

    def _wait_for_night_window(self) -> None:
        if not self.night_only:
            return
        while True:
            now_ist = self._now_fn()
            if now_ist.tzinfo is None:
                now_ist = now_ist.replace(tzinfo=IST)
            else:
                now_ist = now_ist.astimezone(IST)
            if self.in_night_window(now_ist):
                return
            target = now_ist.replace(
                hour=self.night_start_hour,
                minute=0,
                second=0,
                microsecond=0,
            )
            if target <= now_ist:
                target += timedelta(days=1)
            sleep_sec = max(5.0, min(60.0, (target - now_ist).total_seconds()))
            self._sleeper(sleep_sec)

    def wait(self) -> None:
        self._wait_for_night_window()
        if self.current_rate > 0 and self._last_request_at is not None:
            factor = self._rng(1.0 - self.jitter_fraction, 1.0 + self.jitter_fraction)
            target_gap = self.current_rate * factor
            elapsed = self._clock() - self._last_request_at
            if elapsed < target_gap:
                self._sleeper(target_gap - elapsed)
        self._last_request_at = self._clock()
        self.requests += 1

    def observe(self, rtt: float) -> float:
        if rtt > self.slow_rtt_seconds:
            self.current_rate = min(
                self.max_backoff,
                max(self.current_rate * 1.5, min(self.max_backoff, rtt * 0.5)),
            )
        elif rtt < self.fast_rtt_seconds and self.current_rate > self.base_rate:
            self.current_rate = max(self.base_rate, self.current_rate * 0.85)
        self.interval_seconds = self.current_rate
        return self.current_rate

    def backoff_on_error(self) -> float:
        self.current_rate = min(self.max_backoff, max(1.5, self.current_rate * 1.8))
        self.interval_seconds = self.current_rate
        return self.current_rate


class Fetcher(Protocol):
    """One stateful portal session, owned by one worker thread.

    ``records`` yields. It must not build the whole response set first: holding
    one task's output in memory is the failure this package exists to avoid.

    ``counters`` is how throttling reaches the supervisor. Report requests,
    retries, response times and throttle responses from inside the session that
    saw them.
    """

    def records(self, task: Task, pacer: Pacer) -> Iterable[dict[str, Any]]: ...

    def counters(self) -> dict[str, float]: ...


class TaskStore:
    """The SQLite ledger. It is the progress source, and the only one."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'running', 'complete', 'failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_until REAL,
                    rows_written INTEGER NOT NULL DEFAULT 0,
                    output_path TEXT,
                    sha256 TEXT,
                    last_error TEXT,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS tasks_status_idx ON tasks(status, task_key);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        # WAL so a reader checking progress never blocks a writer, and a
        # busy timeout because several worker threads claim at once.
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def seed(self, tasks: Iterable[Task]) -> int:
        """Add tasks that are not already here. Returns how many were added.

        ``INSERT OR IGNORE``, so re-seeding an existing run is safe and a task
        already complete is not reset to pending.
        """
        now = time.time()
        rows = [(t.key, json.dumps(t.payload, ensure_ascii=False, sort_keys=True), now)
                for t in tasks]
        with self._connect() as connection:
            before = connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            connection.executemany(
                "INSERT OR IGNORE INTO tasks (task_key, payload, updated_at) "
                "VALUES (?, ?, ?)", rows)
            after = connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        return after - before

    def claim(self, owner: str, lease_seconds: float) -> Task | None:
        """Take the next task, or a task whose lease has expired.

        ``BEGIN IMMEDIATE`` takes the write lock before the SELECT, so two
        workers cannot read the same pending row and both claim it.
        """
        now = time.time()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM tasks WHERE status = 'pending' "
                "   OR (status = 'running' AND lease_until < ?) "
                "ORDER BY task_key LIMIT 1", (now,)).fetchone()
            if row is None:
                connection.commit()
                return None
            connection.execute(
                "UPDATE tasks SET status = 'running', attempts = attempts + 1, "
                "lease_owner = ?, lease_until = ?, last_error = NULL, updated_at = ? "
                "WHERE task_key = ?",
                (owner, now + lease_seconds, now, row["task_key"]))
            connection.commit()
            return _task_from_row(row)
        finally:
            connection.close()

    def heartbeat(self, task_key: str, owner: str, lease_seconds: float) -> None:
        """Extend this owner's lease. A task that outlives its lease is
        reclaimed, so a long task must say it is still alive."""
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "UPDATE tasks SET lease_until = ?, updated_at = ? "
                "WHERE task_key = ? AND status = 'running' AND lease_owner = ?",
                (now + lease_seconds, now, task_key, owner))

    def publish(self, task_key: str, owner: str, rows_written: int,
                part_path: Path, final_path: Path, sha256: str) -> None:
        """Rename the part into place and mark the task complete, or neither.

        The lease is checked inside the write transaction and again in the
        UPDATE's WHERE clause. A worker whose lease expired while it was
        writing must not publish: another worker has been given the same task
        and its file is the one that counts.
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            held = connection.execute(
                "SELECT 1 FROM tasks WHERE task_key = ? AND status = 'running' "
                "AND lease_owner = ?", (task_key, owner)).fetchone()
            if held is None:
                connection.rollback()
                raise LeaseLost(task_key)
            os.replace(part_path, final_path)
            cursor = connection.execute(
                "UPDATE tasks SET status = 'complete', rows_written = ?, "
                "output_path = ?, sha256 = ?, lease_owner = NULL, "
                "lease_until = NULL, last_error = NULL, updated_at = ? "
                "WHERE task_key = ? AND status = 'running' AND lease_owner = ?",
                (rows_written, str(final_path), sha256, time.time(), task_key, owner))
            if cursor.rowcount != 1:
                connection.rollback()
                raise LeaseLost(task_key)
            connection.commit()
        finally:
            connection.close()

    def fail(self, task_key: str, owner: str, error: BaseException,
             max_attempts: int) -> str:
        """Return the task to the queue, or retire it. Returns the new status.

        ``max_attempts`` counts attempts, not retries. At 3 a task is tried
        three times in total and then marked ``failed``.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT attempts FROM tasks WHERE task_key = ?", (task_key,)).fetchone()
            if row is None:
                raise KeyError(task_key)
            status = "failed" if row["attempts"] >= max_attempts else "pending"
            connection.execute(
                "UPDATE tasks SET status = ?, lease_owner = NULL, lease_until = NULL, "
                "last_error = ?, updated_at = ? WHERE task_key = ? AND lease_owner = ?",
                (status, f"{type(error).__name__}: {error}"[:500], time.time(),
                 task_key, owner))
        return status

    def refund(self, task_keys: Iterable[str]) -> None:
        """Give back one attempt per key, and reopen a task it had retired.

        For failures the source caused. A key listed twice gets two back.
        """
        now = time.time()
        with self._connect() as connection:
            connection.executemany(
                "UPDATE tasks SET attempts = MAX(attempts - 1, 0), updated_at = ?, "
                "status = CASE status WHEN 'failed' THEN 'pending' ELSE status END "
                "WHERE task_key = ? AND status != 'complete'",
                [(now, key) for key in task_keys])

    def control_task(self, index: int) -> tuple[Task, bool] | None:
        """``(task, known_good)`` to test the source with, or None if no task fits.

        A completed task that produced rows is a positive control: it worked
        before, so a failure now is the source's. A run with no such task has
        only pending ones to ask with, and a run that retired every task has
        only failed ones. ``index`` rotates through the
        candidates, so one bad task cannot answer for the source every time.
        """
        for where, order, known_good in (
                ("status = 'complete' AND rows_written > 0", "updated_at DESC", True),
                ("status = 'pending'", "task_key", False),
                ("status = 'failed'", "task_key", False)):
            with self._connect() as connection:
                count = connection.execute(
                    f"SELECT COUNT(*) FROM tasks WHERE {where}").fetchone()[0]
                if count:
                    row = connection.execute(
                        f"SELECT * FROM tasks WHERE {where} "
                        f"ORDER BY {order}, task_key LIMIT 1 OFFSET ?",
                        (index % count,)).fetchone()
                    if row is not None:
                        return _task_from_row(row), known_good
        return None

    def summary(self) -> dict[str, int]:
        """Counts by status, plus the totals. Read from the ledger, never from
        the output directory."""
        result: dict[str, int] = {name: 0 for name in STATUSES}
        with self._connect() as connection:
            for row in connection.execute(
                    "SELECT status, COUNT(*) AS count FROM tasks GROUP BY status"):
                result[row["status"]] = row["count"]
            totals = connection.execute(
                "SELECT COALESCE(SUM(rows_written), 0) AS rows_written, "
                "COALESCE(SUM(attempts), 0) AS attempts FROM tasks").fetchone()
        result["rows_written"] = totals["rows_written"]
        result["attempts"] = totals["attempts"]
        result["tasks"] = sum(result[name] for name in STATUSES)
        return result

    def rows(self, status: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM tasks"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        with self._connect() as connection:
            return [dict(row) for row in
                    connection.execute(query + " ORDER BY task_key", params)]


class AtomicWriter:
    """Stream one task into a ``.part`` file. The supervisor publishes it."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def paths(self, task: Task, owner: str) -> tuple[Path, Path]:
        """``(part, final)`` for one task and one owner.

        The owner is in the part name so two workers holding the same task
        after a lease expiry write two different files. Only one of them wins
        the fenced publish, and the loser's bytes were never in the final path.
        """
        name = _safe(task.key) + ".jsonl.gz"
        directory = self.root
        return directory / f"{name}.{_safe(owner)}.part", directory / name

    def write_partial(self, task: Task, owner: str, records: Iterable[dict[str, Any]],
                      heartbeat: Callable[[], None] | None = None,
                      heartbeat_every: int = 100) -> tuple[Path, Path, int, str]:
        part_path, final_path = self.paths(task, owner)
        part_path.parent.mkdir(parents=True, exist_ok=True)
        rows_written = 0
        with gzip.open(part_path, "wt", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                rows_written += 1
                if heartbeat and rows_written % heartbeat_every == 0:
                    heartbeat()
        return part_path, final_path, rows_written, _sha256(part_path)

    def sweep_abandoned_parts(self, older_than_seconds: float) -> int:
        """Delete ``.part`` files no live lease can explain. Returns the count.

        Age is the whole test, and it has to be. A part file belonging to
        ANOTHER owner may be a dead worker's leftover or a live worker's
        half-written file, and the two look identical. Deleting by name — which
        the prototype did on every successful publish — can therefore unlink a
        file another thread is writing. Nothing older than twice the lease can
        still be live, so that is what goes.
        """
        cutoff = time.time() - older_than_seconds
        removed = 0
        for stale in self.root.glob("*.part"):
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
                    removed += 1
            except OSError:  # pragma: no cover - another worker got there first
                continue
        return removed


class Supervisor:
    """Run bounded stateful workers as threads inside one process.

    A source that stops answering is waited out by default. A fetcher whose
    tasks hold many requests should report each one to :attr:`breaker` and let
    :class:`CircuitBreakerTripped` propagate, so a stall shows within one task.
    A fetcher that reports nothing is still covered: every failed task counts
    as one failure and every published task as one success.

    ``cooldown_seconds`` is the wait between tests of a stalled source.
    ``stall_limit_seconds`` is how long a run may go without a published task
    after the breaker trips. Past it, :meth:`run` raises :class:`SourceStalled`.
    At 0 the run stops at the first confirmed stall.
    """

    def __init__(self, store: TaskStore, output_root: Path,
                 fetcher_factory: Callable[[str], Fetcher], *,
                 workers: int = 3, pace_seconds: float = 1.0,
                 lease_seconds: float = 300.0, max_attempts: int = 3,
                 breaker: CircuitBreaker | None = None,
                 cooldown_seconds: float = 600.0,
                 stall_limit_seconds: float = 12 * 3600.0,
                 log=None) -> None:
        if workers < 1:
            raise ValueError("workers must be positive")
        if cooldown_seconds < 0 or stall_limit_seconds < 0:
            raise ValueError("cooldown_seconds and stall_limit_seconds must not be negative")
        self.store = store
        self.writer = AtomicWriter(output_root)
        self.fetcher_factory = fetcher_factory
        self.workers = workers
        self.pace_seconds = pace_seconds
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.run_id = uuid.uuid4().hex[:12]
        self._log = log
        #: Summed from every fetcher's own counters. Throttling is reported by
        #: the session that met it, never inferred from a worker exit.
        self.counters: Counter[str] = Counter()
        self._counters_lock = threading.Lock()
        self.breaker = breaker if breaker is not None else CircuitBreaker()
        self.cooldown_seconds = cooldown_seconds
        self.stall_limit_seconds = stall_limit_seconds
        # Everything below is guarded by the gate.
        self._gate = threading.Condition()
        self._recovering = False
        self._source_down = False
        self._gave_up = False
        self._tripped_at: float | None = None
        self._unpublished_failures: list[tuple[float, str]] = []
        self._last_error: BaseException | None = None
        self._controls_tried = 0

    def log(self, msg: str) -> None:
        if self._log:
            self._log(msg)

    def run(self) -> dict[str, int]:
        # Before any worker starts, and only here: at this moment no lease this
        # run owns can exist, so an old part file is unambiguously abandoned.
        removed = self.writer.sweep_abandoned_parts(self.lease_seconds * 2)
        if removed:
            self.log(f"swept {removed} abandoned part file(s)")
        threads = [threading.Thread(target=self._worker,
                                    args=(f"{self.run_id}:worker-{index}",),
                                    daemon=False)
                   for index in range(self.workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        summary = self.store.summary()
        if self._gave_up:
            waited = time.monotonic() - (self._tripped_at or time.monotonic())
            raise SourceStalled(waited, summary, self._last_error)
        return summary

    def _worker(self, owner: str) -> None:
        fetcher = self.fetcher_factory(owner)
        pacer = Pacer(self.pace_seconds)
        while True:
            if self._recovering or self._gave_up or self.breaker.tripped:
                self._collect(fetcher)
                if not self._recover(owner):
                    return
                # A portal session rarely outlives the stall that stopped it.
                fetcher = self.fetcher_factory(owner)
            task = self.store.claim(owner, self.lease_seconds)
            if task is None:
                self._collect(fetcher)
                return
            # The path is taken BEFORE the write, because the write is where
            # the failure happens. Reading it off a return value means never
            # reading it on the path that needs it.
            part_path, _ = self.writer.paths(task, owner)
            claimed_at = time.monotonic()
            try:
                part_path, final_path, rows, digest = self.writer.write_partial(
                    task, owner, fetcher.records(task, pacer),
                    heartbeat=lambda: self.store.heartbeat(
                        task.key, owner, self.lease_seconds))
                self.store.publish(task.key, owner, rows, part_path, final_path, digest)
                self._record_publish(claimed_at)
                self.log(f"{owner} published {task.key} rows={rows}")
            except BaseException as error:  # noqa: BLE001
                # The part file goes with the failure. The prototype removed
                # parts only after a SUCCESSFUL publish, so every failed task
                # left one behind and the directory filled with files that
                # look like work in progress forever.
                part_path.unlink(missing_ok=True)
                status = self.store.fail(task.key, owner, error, self.max_attempts)
                self.log(f"{owner} {status} {task.key}: {type(error).__name__}: {error}")
                self._record_failure(task.key, error)
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    self._collect(fetcher)
                    raise

    def _record_publish(self, claimed_at: float) -> None:
        self.breaker.record_success()
        with self._gate:
            # A task claimed before a failure and published after it does not
            # show that the source was up when that failure happened.
            self._unpublished_failures = [
                (at, key) for at, key in self._unpublished_failures if at >= claimed_at]
            if not (self._recovering or self._gave_up):
                self._tripped_at = None

    def _record_failure(self, task_key: str, error: BaseException) -> None:
        # A lost lease and a deliberate exit say nothing about the source.
        if isinstance(error, (LeaseLost, KeyboardInterrupt, SystemExit)):
            return
        # A trip from this breaker was counted when it was raised. A trip from
        # an adapter's own breaker was not, and it must open this one too.
        if not (isinstance(error, CircuitBreakerTripped) and self.breaker.tripped):
            try:
                self.breaker.record_failure(error)
            except CircuitBreakerTripped:
                pass
        with self._gate:
            self._last_error = error
            self._unpublished_failures.append((time.monotonic(), task_key))
            if self._source_down:
                self._refund_failures()

    def _refund_failures(self) -> None:
        self.store.refund(key for _, key in self._unpublished_failures)
        self._unpublished_failures.clear()

    def _recover(self, owner: str) -> bool:
        """Park until the source answers. False when the run must stop.

        The first worker here tests the source. The others wait for its answer,
        so a stalled portal gets one request sequence per cool-down and not one
        per worker.
        """
        with self._gate:
            if self._recovering:
                while self._recovering:
                    self._gate.wait()
                return not self._gave_up
            if self._gave_up:
                return False
            if not self.breaker.tripped:
                return True
            self._recovering = True
            # A second trip with nothing published since the first is not a
            # fresh stall, so it waits before it asks.
            ask_first = self._tripped_at is None
            if ask_first:
                self._tripped_at = time.monotonic()
            tripped_at = self._tripped_at
        self.log(f"circuit breaker open after {self.breaker.consecutive_errors} "
                 f"consecutive failure(s): {self._last_error}")
        answered = False
        gave_up = False
        try:
            while True:
                if not ask_first:
                    remaining = self.stall_limit_seconds - (time.monotonic() - tripped_at)
                    time.sleep(max(0.0, min(self.cooldown_seconds, remaining)))
                ask_first = False
                answered = self._source_answers(owner)
                if answered:
                    break
                with self._gate:
                    self._source_down = True
                    self._refund_failures()
                waited = time.monotonic() - tripped_at
                gave_up = waited >= self.stall_limit_seconds
                if gave_up:
                    self.log(f"source still down after {waited:.0f}s; stopping")
                    break
                self.log(f"source down for {waited:.0f}s; next test in "
                         f"{self.cooldown_seconds:.0f}s")
        except BaseException:
            # The adapter chose to exit. The next worker asks at once, so it
            # meets the same exit now and not after a cool-down.
            with self._gate:
                self._tripped_at = None
            raise
        finally:
            with self._gate:
                if answered:
                    self.breaker.record_success()
                    self._unpublished_failures.clear()
                self._gave_up = gave_up
                # Once the run gives up, a task still in hand fails against
                # the same stall, so it gets its attempt back too.
                self._source_down = gave_up
                self._recovering = False
                self._gate.notify_all()
        if answered:
            self.log(f"source answers after {time.monotonic() - tripped_at:.0f}s; resuming")
        return answered

    def _source_answers(self, owner: str) -> bool:
        """Fetch the first record of a control task and throw it away."""
        control = self.store.control_task(self._controls_tried)
        self._controls_tried += 1
        if control is None:
            return True
        task, known_good = control
        fetcher = None
        try:
            fetcher = self.fetcher_factory(owner)
            records = iter(fetcher.records(task, Pacer(self.pace_seconds)))
            got_record = next(records, None) is not None
            close = getattr(records, "close", None)
            if close is not None:
                close()
        except Exception as error:  # noqa: BLE001 - any failure means "not yet"
            self._last_error = error
            self.log(f"control task {task.key} failed: {type(error).__name__}: {error}")
            return False
        finally:
            if fetcher is not None:
                self._collect(fetcher)
        if known_good and not got_record:
            self._last_error = LookupError(f"control task {task.key} returned no records")
            self.log(str(self._last_error))
            return False
        return True

    def _collect(self, fetcher: Fetcher) -> None:
        """Fold one finished worker's counters into the run's.

        A fetcher that reports nothing is not an error. It is a fetcher that
        chose not to count, and the supervisor must not invent numbers for it.
        """
        report = getattr(fetcher, "counters", None)
        if not callable(report):
            return
        try:
            values = report() or {}
        except Exception as exc:  # noqa: BLE001 - counting must not fail a run
            self.log(f"counters unavailable: {type(exc).__name__}: {exc}")
            return
        with self._counters_lock:
            for name, value in values.items():
                self.counters[name] += value


def validate_final_outputs(root: Path, *, id_field: str = "record_id") -> dict[str, int]:
    """Read the finalized files. ``.part`` files are excluded, on purpose.

    An active file is never completion evidence. A check that counts every file
    in the directory reports a task as done while it is still being written,
    which is the failure the atomic publish exists to prevent — and a validator
    that undoes it is worse than none.
    """
    root = Path(root)
    result = {"files": 0, "rows": 0, "corrupt": 0, "duplicate_records": 0}
    seen: set[str] = set()
    for path in sorted(root.rglob("*.jsonl.gz")):
        result["files"] += 1
        try:
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                for line in stream:
                    record = json.loads(line)
                    result["rows"] += 1
                    identifier = record.get(id_field)
                    if identifier is None:
                        continue
                    if identifier in seen:
                        result["duplicate_records"] += 1
                    seen.add(identifier)
        except (OSError, EOFError, json.JSONDecodeError):
            result["corrupt"] += 1
    return result


def _task_from_row(row: sqlite3.Row) -> Task:
    try:
        payload = json.loads(row["payload"])
    except (json.JSONDecodeError, TypeError):
        payload = {}
    return Task(key=row["task_key"], payload=payload if isinstance(payload, dict) else {})


def _safe(value: str) -> str:
    return _SAFE.sub("_", value).strip("_") or "unknown"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
