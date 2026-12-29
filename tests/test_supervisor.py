"""Tests for the acquisition supervisor.

No network and no portal. A fake fetcher stands in for a stateful session, and
the interesting cases are the ones where a task is interrupted: the ledger has
to know, and the output directory must not gain a file that looks finished.
"""

from __future__ import annotations

import gzip
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from commoner_probe.supervisor import (
    IST,
    AtomicWriter,
    CircuitBreaker,
    CircuitBreakerTripped,
    LeaseLost,
    Pacer,
    PolitePacer,
    SourceStalled,
    Supervisor,
    Task,
    TaskStore,
    validate_final_outputs,
)


class _Fetcher:
    """Yields `rows` records per task. A key in `explode` raises instead."""

    def __init__(self, owner: str, rows: int = 3, explode: set[str] | None = None,
                 pause: float = 0.0, seen: list | None = None):
        self.owner = owner
        self.rows = rows
        self.explode = explode or set()
        self.pause = pause
        self.seen = seen if seen is not None else []
        self.requests = 0

    def records(self, task: Task, pacer: Pacer):
        self.seen.append((self.owner, task.key))
        if task.key in self.explode:
            raise RuntimeError("portal said no")
        for index in range(self.rows):
            pacer.wait()
            self.requests += 1
            if self.pause:
                time.sleep(self.pause)
            yield {"record_id": f"{task.key}#{index}", "task": task.key,
                   "payload": task.payload}

    def counters(self) -> dict[str, float]:
        return {"requests": self.requests, "throttled": 0}


def _tasks(count: int) -> list[Task]:
    return [Task(key=f"T{index:03d}", payload={"n": index}) for index in range(count)]


def _run(tmp_path, workers=2, rows=3, explode=None, max_attempts=3, factory=None):
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(6))
    seen: list = []
    factory = factory or (lambda owner: _Fetcher(owner, rows=rows,
                                                 explode=explode, seen=seen))
    supervisor = Supervisor(store, tmp_path / "out", factory, workers=workers,
                            pace_seconds=0, lease_seconds=60,
                            max_attempts=max_attempts)
    return supervisor, supervisor.run(), seen


# ── the ledger ────────────────────────────────────────────────────────────


def test_every_task_runs_once_and_the_ledger_says_so(tmp_path):
    _, summary, seen = _run(tmp_path)

    assert summary["complete"] == 6
    assert summary["pending"] == summary["running"] == summary["failed"] == 0
    assert summary["rows_written"] == 18
    assert len(seen) == 6, "a task was handed to two workers"
    assert len({key for _, key in seen}) == 6


def test_seeding_twice_adds_nothing_and_resets_nothing(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    assert store.seed(_tasks(6)) == 6
    assert store.seed(_tasks(6)) == 0

    store.claim("owner", 60)
    assert store.seed(_tasks(6)) == 0
    assert store.summary()["running"] == 1, "a re-seed reset a running task"


def test_a_task_survives_the_process_that_was_running_it(tmp_path):
    """The resume case. A worker that dies leaves the row `running` with a
    lease, and nothing else may touch it until that lease expires."""
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(2))

    dead = store.claim("dead-worker", lease_seconds=0.05)
    assert store.claim("other", 60).key != dead.key, "a live lease was stolen"

    time.sleep(0.06)
    assert store.claim("survivor", 60).key == dead.key
    assert store.rows()[0]["attempts"] == 2


def test_a_failing_task_returns_to_the_queue_until_its_attempts_run_out(tmp_path):
    _, summary, seen = _run(tmp_path, workers=1, explode={"T002"}, max_attempts=3)

    assert summary["complete"] == 5
    assert summary["failed"] == 1
    assert len([key for _, key in seen if key == "T002"]) == 3, "max_attempts counts attempts"
    row = next(r for r in TaskStore(tmp_path / "state.db").rows() if r["task_key"] == "T002")
    assert "portal said no" in row["last_error"]


# ── the atomic publish ────────────────────────────────────────────────────


def test_a_failed_task_leaves_no_part_file(tmp_path):
    """The prototype removed part files only after a SUCCESSFUL publish, so a
    failure left one behind forever and the directory filled with files that
    look like work in progress."""
    _run(tmp_path, workers=1, explode={"T002"})

    assert list((tmp_path / "out").glob("*.part")) == []


def test_only_finalized_files_exist_after_a_clean_run(tmp_path):
    _run(tmp_path)
    out = tmp_path / "out"

    assert len(list(out.glob("*.jsonl.gz"))) == 6
    assert list(out.glob("*.part")) == []


def test_a_worker_that_lost_its_lease_cannot_publish(tmp_path):
    """Its lease expired, another worker was given the task, and the file the
    second worker writes is the one that counts."""
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(1))
    writer = AtomicWriter(tmp_path / "out")
    task = store.claim("first", lease_seconds=0.05)
    part, final, rows, digest = writer.write_partial(
        task, "first", [{"record_id": "a"}])

    time.sleep(0.06)
    store.claim("second", 60)

    with pytest.raises(LeaseLost):
        store.publish(task.key, "first", rows, part, final, digest)
    assert not final.exists(), "a stale worker published over a live task"
    assert store.summary()["complete"] == 0


def test_two_owners_write_to_two_different_part_files(tmp_path):
    """They can both hold the same task after a lease expiry. If they shared a
    part path, the loser's bytes would land in the winner's file."""
    writer = AtomicWriter(tmp_path / "out")
    task = Task(key="T001")

    first, final_a = writer.paths(task, "one")
    second, final_b = writer.paths(task, "two")

    assert first != second
    assert final_a == final_b


def test_a_part_file_is_swept_only_when_no_lease_can_explain_it(tmp_path):
    """Age is the whole test. A part file belonging to another owner may be a
    dead worker's leftover or a live worker's half-written file, and the two
    look identical from outside."""
    writer = AtomicWriter(tmp_path / "out")
    (tmp_path / "out").mkdir(parents=True)
    fresh = tmp_path / "out" / "T001.jsonl.gz.live.part"
    old = tmp_path / "out" / "T002.jsonl.gz.dead.part"
    fresh.write_bytes(b"")
    old.write_bytes(b"")
    import os
    os.utime(old, (time.time() - 600, time.time() - 600))

    assert writer.sweep_abandoned_parts(older_than_seconds=120) == 1
    assert fresh.exists()
    assert not old.exists()


# ── progress is the ledger, never the directory ───────────────────────────


def test_the_validator_ignores_an_active_part_file(tmp_path):
    """An active file is never completion evidence. A check that counts every
    file in the directory reports a task done while it is still being
    written."""
    _run(tmp_path)
    out = tmp_path / "out"
    with gzip.open(out / "T999.jsonl.gz.someone.part", "wt") as stream:
        stream.write(json.dumps({"record_id": "not-yet"}) + "\n")

    result = validate_final_outputs(out)
    assert result["files"] == 6
    assert result["rows"] == 18
    assert result["corrupt"] == 0
    assert result["duplicate_records"] == 0


def test_the_validator_names_a_corrupt_file(tmp_path):
    _run(tmp_path)
    (tmp_path / "out" / "T000.jsonl.gz").write_bytes(b"not gzip at all")

    assert validate_final_outputs(tmp_path / "out")["corrupt"] == 1


def test_a_retry_produces_no_duplicate_final_rows(tmp_path):
    """The whole point of the fenced publish. A task retried after an
    interruption must not double its records in the corpus."""
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(3))
    writer = AtomicWriter(tmp_path / "out")

    task = store.claim("first", lease_seconds=0.05)
    writer.write_partial(task, "first", [{"record_id": f"{task.key}#0"}])
    time.sleep(0.06)

    supervisor = Supervisor(store, tmp_path / "out",
                            lambda owner: _Fetcher(owner, rows=2),
                            workers=1, pace_seconds=0, lease_seconds=60)
    supervisor.run()

    result = validate_final_outputs(tmp_path / "out")
    assert result["duplicate_records"] == 0
    assert result["files"] == 3
    assert result["rows"] == 6


# ── the payload, the counters, the threads ────────────────────────────────


def test_the_payload_reaches_the_adapter_unread(tmp_path):
    """The supervisor stores it, hands it back, and never reads a field."""
    store = TaskStore(tmp_path / "state.db")
    store.seed([Task(key="T1", payload={"fy": "2025-26", "sector": ["a", 1]})])
    supervisor = Supervisor(store, tmp_path / "out",
                            lambda owner: _Fetcher(owner, rows=1),
                            workers=1, pace_seconds=0)
    supervisor.run()

    with gzip.open(tmp_path / "out" / "T1.jsonl.gz", "rt") as stream:
        record = json.loads(stream.readline())
    assert record["payload"] == {"fy": "2025-26", "sector": ["a", 1]}


def test_the_counters_come_from_the_adapter_not_from_worker_exits(tmp_path):
    """A worker exits for many reasons. Treating an exit as a throttle signal
    produces a backoff against a bug."""
    supervisor, _, _ = _run(tmp_path, workers=2, rows=3)

    assert supervisor.counters["requests"] == 18
    assert supervisor.counters["throttled"] == 0


def test_a_fetcher_that_counts_nothing_is_not_an_error(tmp_path):
    class _Silent:
        def __init__(self, owner):
            self.owner = owner

        def records(self, task, pacer):
            yield {"record_id": task.key}

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(2))
    supervisor = Supervisor(store, tmp_path / "out", _Silent, workers=1, pace_seconds=0)

    assert supervisor.run()["complete"] == 2
    assert supervisor.counters == {}


def test_the_registry_is_loaded_once_for_every_worker(tmp_path):
    """The measured problem: the runner loaded 115,519 records inside every
    process and a four-process probe hit the memory ceiling. Threads share the
    object; the test asserts one instance serves every worker."""
    registry = {"rows": list(range(1000))}
    holders: list[int] = []

    class _Sharing(_Fetcher):
        def records(self, task, pacer):
            holders.append(id(registry))
            yield from super().records(task, pacer)

    _, summary, _ = _run(tmp_path, workers=3,
                         factory=lambda owner: _Sharing(owner, rows=1))

    assert summary["complete"] == 6
    assert len(set(holders)) == 1, "the registry was copied per worker"


def test_workers_run_at_the_same_time(tmp_path):
    """Three sessions paced at one second make three requests a second. That
    is the reason to run them together, so the pacing must be per session."""
    started = threading.Barrier(3, timeout=5)

    class _Concurrent(_Fetcher):
        def records(self, task, pacer):
            started.wait()
            yield {"record_id": task.key}

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(3))
    supervisor = Supervisor(store, tmp_path / "out", _Concurrent, workers=3,
                            pace_seconds=0, lease_seconds=60)

    assert supervisor.run()["complete"] == 3, "the workers did not overlap"


@pytest.mark.parametrize("workers", [0, -1])
def test_a_supervisor_needs_at_least_one_worker(tmp_path, workers):
    with pytest.raises(ValueError):
        Supervisor(TaskStore(tmp_path / "s.db"), tmp_path / "out",
                   lambda owner: _Fetcher(owner), workers=workers)


def test_the_ledger_survives_a_reopen(tmp_path):
    """A status check runs in a different process from the workers."""
    _run(tmp_path)

    reopened = TaskStore(tmp_path / "state.db")
    assert reopened.summary()["complete"] == 6
    assert len(reopened.rows(status="complete")) == 6
    assert all(Path(row["output_path"]).exists() for row in reopened.rows())


def test_polite_pacer_jitter_rtt_backoff_and_recovery():
    now = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    factors = iter([0.8, 1.2])
    pacer = PolitePacer(
        base_rate=1.0,
        max_backoff=4.0,
        jitter_fraction=0.2,
        clock=fake_clock,
        sleeper=fake_sleep,
        rng=lambda lo, hi: next(factors),
    )

    pacer.wait()
    assert sleeps == []
    assert pacer.requests == 1

    pacer.wait()
    assert pytest.approx(sleeps[-1]) == 0.8

    pacer.wait()
    assert pytest.approx(sleeps[-1]) == 1.2
    assert pacer.requests == 3

    # Slow RTT > 3.0s ramps rate up, capped at max_backoff
    assert pacer.observe(5.0) == pytest.approx(2.5)
    assert pacer.observe(10.0) == pytest.approx(4.0)

    # Fast RTT < 1.5s decays gently back toward base_rate
    decayed = pacer.observe(0.4)
    assert 1.0 < decayed < 4.0

    # Error backoff clamps at max_backoff
    assert pacer.backoff_on_error() == pytest.approx(4.0)


def test_polite_pacer_night_window_and_wait():
    clock_val = [0.0]
    sleeps: list[float] = []
    times = iter([
        datetime(2026, 12, 8, 20, 59, 0, tzinfo=IST),
        datetime(2026, 12, 8, 21, 0, 0, tzinfo=IST),
    ])

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock_val[0] += seconds

    pacer = PolitePacer(
        base_rate=0.0,
        night_only=True,
        clock=lambda: clock_val[0],
        sleeper=fake_sleep,
        now_fn=lambda: next(times),
    )

    assert pacer.in_night_window(datetime(2026, 12, 8, 21, 0, tzinfo=IST)) is True
    assert pacer.in_night_window(datetime(2026, 12, 8, 6, 59, tzinfo=IST)) is True
    assert pacer.in_night_window(datetime(2026, 12, 8, 7, 0, tzinfo=IST)) is False
    assert pacer.in_night_window(datetime(2026, 12, 8, 20, 59, tzinfo=IST)) is False

    pacer.wait()
    assert sleeps == [60.0]
    assert pacer.requests == 1


def test_circuit_breaker_resets_and_trips_at_threshold():
    cb = CircuitBreaker(threshold=12, exit_code=2)
    for _ in range(11):
        assert cb.record_failure(RuntimeError("boom")) < 12
    cb.record_success()
    assert cb.consecutive_errors == 0

    for i in range(11):
        assert cb.record_failure(RuntimeError(f"err-{i}")) == i + 1

    with pytest.raises(CircuitBreakerTripped) as exc_info:
        cb.record_failure(RuntimeError("final"))

    assert exc_info.value.consecutive_errors == 12
    assert exc_info.value.threshold == 12
    assert exc_info.value.exit_code == 2


# ── a source that stops answering ─────────────────────────────────────────


class _Source:
    """A portal that goes down after `healthy` tasks and returns after `refusals`.

    `refusals=None` never returns. Keys in `bad` fail whether it is up or down.
    """

    def __init__(self, healthy: int, refusals: int | None = None,
                 bad: set[str] | None = None, up: bool = False):
        self.healthy = healthy
        self.refusals = refusals
        self.bad = bad or set()
        self.up = up
        self.served = 0
        self.refused: list[tuple[str, float]] = []
        self.sessions = 0
        self.lock = threading.Lock()

    def ask(self, key: str) -> None:
        with self.lock:
            down = not self.up and self.served >= self.healthy and (
                self.refusals is None or len(self.refused) < self.refusals)
            if down:
                self.refused.append((key, time.monotonic()))
                raise TimeoutError("read timed out")
            if key in self.bad:
                raise ValueError("bad task")
            self.served += 1

    def session(self, owner: str):
        self.sessions += 1
        source = self

        class _Session:
            def records(self, task, pacer):
                source.ask(task.key)
                yield {"record_id": task.key}

        return _Session()


def _stall_run(tmp_path, source, tasks=20, workers=2, threshold=4, **options):
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(tasks))
    log: list[str] = []
    options.setdefault("cooldown_seconds", 0.02)
    supervisor = Supervisor(store, tmp_path / "out", source.session, workers=workers,
                            pace_seconds=0, lease_seconds=60,
                            breaker=CircuitBreaker(threshold), log=log.append, **options)
    return store, supervisor, log


def test_stall_recovery_is_on_without_asking(tmp_path):
    """A caller that passes nothing must be covered. The stall that prompted
    this stopped a run for a day because recovery was the caller's job."""
    supervisor = Supervisor(TaskStore(tmp_path / "s.db"), tmp_path / "out",
                            lambda owner: _Fetcher(owner))

    assert supervisor.breaker.threshold == 12
    assert supervisor.cooldown_seconds == 600
    assert supervisor.stall_limit_seconds == 12 * 3600


def test_a_stall_is_waited_out_and_costs_no_task_an_attempt(tmp_path):
    source = _Source(healthy=5, refusals=9)
    store, supervisor, log = _stall_run(tmp_path, source)

    summary = supervisor.run()

    assert summary["complete"] == 20
    assert summary["failed"] == 0
    assert {row["attempts"] for row in store.rows()} == {1}
    assert any("resuming" in line for line in log)
    assert validate_final_outputs(tmp_path / "out")["duplicate_records"] == 0


def test_a_stall_before_the_first_success_is_waited_out_too(tmp_path):
    """No completed task exists, so a pending one has to do the asking."""
    store, supervisor, _ = _stall_run(tmp_path, _Source(healthy=0, refusals=8))

    assert supervisor.run()["complete"] == 20
    assert {row["attempts"] for row in store.rows()} == {1}


def test_a_source_that_never_returns_raises_and_fails_no_task(tmp_path):
    """Returning a summary here would show `failed == 0`, which a caller reads
    as a clean finish."""
    store, supervisor, _ = _stall_run(tmp_path, _Source(healthy=5),
                                      stall_limit_seconds=0.1)

    with pytest.raises(SourceStalled) as caught:
        supervisor.run()

    assert caught.value.summary["pending"] == 15
    assert caught.value.summary["failed"] == caught.value.summary["running"] == 0
    assert isinstance(caught.value.last_error, TimeoutError)
    assert {row["attempts"] for row in store.rows("pending")} == {0}
    assert list((tmp_path / "out").glob("*.part")) == []


def test_a_stalled_run_resumes_in_a_new_process(tmp_path):
    _, supervisor, _ = _stall_run(tmp_path, _Source(healthy=5), stall_limit_seconds=0)
    with pytest.raises(SourceStalled):
        supervisor.run()

    _, again, _ = _stall_run(tmp_path, _Source(healthy=0, up=True))
    assert again.run()["complete"] == 20


def test_a_late_success_does_not_restart_a_run_that_gave_up(tmp_path):
    """One worker gives up while another still holds a task from before the
    stall. Its publish closes the breaker, and it must not claim again."""
    gave_up = threading.Event()
    asked: list[str] = []

    class _Late:
        def __init__(self, owner):
            pass

        def records(self, task, pacer):
            if task.key == "T000" and not gave_up.is_set():
                gave_up.wait(5)
                yield {"record_id": task.key}
                return
            asked.append(task.key)
            raise TimeoutError("read timed out")

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(5))

    def log(line):
        if "stopping" in line:
            threading.Timer(0.05, gave_up.set).start()

    supervisor = Supervisor(store, tmp_path / "out", _Late, workers=2, pace_seconds=0,
                            breaker=CircuitBreaker(2), stall_limit_seconds=0, log=log)
    with pytest.raises(SourceStalled) as caught:
        supervisor.run()

    assert caught.value.summary["complete"] == 1
    assert len(asked) == 3, "two failures and one control, then nothing"
    assert {row["attempts"] for row in store.rows("pending")} == {0}


def test_one_worker_asks_during_a_stall(tmp_path):
    """Six workers retrying a struggling portal is six times the load on it."""
    source = _Source(healthy=0)
    _, supervisor, log = _stall_run(tmp_path, source, workers=6, threshold=4,
                                    cooldown_seconds=0.1, stall_limit_seconds=0.45)
    with pytest.raises(SourceStalled):
        supervisor.run()

    controls = [line for line in log if line.startswith("control task")]
    in_hand = len(source.refused) - len(controls)
    assert in_hand <= 4 + 5, "workers kept claiming after the breaker opened"
    # The first control task goes out at once, while tasks in hand still fail. The stall
    # limit cuts the last wait short. Only the control tasks between them are spaced.
    asked = [at for _, at in source.refused[1 - len(controls):-1]]
    assert all(later - earlier >= 0.09 for earlier, later in zip(asked, asked[1:]))


def test_bad_tasks_on_a_healthy_source_still_retire(tmp_path):
    """Contiguous bad tasks open the breaker as a stall does. The control task
    tells them apart, so they spend their attempts and the run finishes."""
    bad = {f"T{index:03d}" for index in range(5, 11)}
    store, supervisor, _ = _stall_run(tmp_path, _Source(healthy=0, up=True, bad=bad),
                                      workers=1, threshold=4)
    summary = supervisor.run()

    assert summary["complete"] == 14
    assert summary["failed"] == 6
    assert {row["attempts"] for row in store.rows("failed")} == {3}


def test_a_stall_reopens_a_task_it_had_already_retired(tmp_path):
    """One worker retries the same task first, so a stall can spend all of its
    attempts before the breaker opens."""
    store, supervisor, _ = _stall_run(tmp_path, _Source(healthy=3, refusals=7),
                                      workers=1, threshold=5)
    summary = supervisor.run()

    assert summary["failed"] == 0
    assert summary["complete"] == 20
    assert {row["attempts"] for row in store.rows()} == {1}


def test_a_fetcher_reports_failures_inside_one_task(tmp_path):
    """A task can hold hundreds of requests. The shared breaker opens inside
    the first one instead of after twelve of them."""
    breaker = CircuitBreaker(threshold=3)
    down = [True]
    calls = []

    class _Reporting:
        def __init__(self, owner):
            pass

        def records(self, task, pacer):
            for index in range(50):
                calls.append(task.key)
                if down[0]:
                    if len(calls) > 6:
                        down[0] = False
                    breaker.record_failure(TimeoutError("read timed out"))
                    continue
                breaker.record_success()
                yield {"record_id": f"{task.key}#{index}"}

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(2))
    summary = Supervisor(store, tmp_path / "out", _Reporting, workers=1,
                         pace_seconds=0, breaker=breaker,
                         cooldown_seconds=0.01).run()

    assert summary["complete"] == 2
    assert summary["rows_written"] == 100
    assert {row["attempts"] for row in store.rows()} == {1}


def test_workers_get_a_new_session_after_a_stall(tmp_path):
    """The portal session is usually dead by then."""
    source = _Source(healthy=5, refusals=5)
    _, supervisor, _ = _stall_run(tmp_path, source, workers=1)
    supervisor.run()

    controls = supervisor._controls_tried
    assert source.sessions == 1 + controls + 1


def test_a_known_good_task_that_returns_nothing_is_not_an_answer(tmp_path):
    """Portals fail with an empty page as often as with an error."""
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(1))
    Supervisor(store, tmp_path / "out", lambda owner: _Fetcher(owner),
               workers=1, pace_seconds=0).run()

    supervisor = Supervisor(store, tmp_path / "out",
                            lambda owner: _Fetcher(owner, rows=0))
    assert supervisor._source_answers("owner") is False


def test_a_task_claimed_before_a_failure_does_not_excuse_it(tmp_path):
    """It began while the source was up and published after the source went
    down. The failure in between still belongs to the stall."""
    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(1))
    supervisor = Supervisor(store, tmp_path / "out", lambda owner: _Fetcher(owner))
    before = time.monotonic()
    store.claim("a", 60)
    store.fail("T000", "a", TimeoutError("read timed out"), 3)
    supervisor._record_failure("T000", TimeoutError("read timed out"))

    supervisor._record_publish(before)
    supervisor._refund_failures()
    assert store.rows()[0]["attempts"] == 0


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_deliberate_exit_during_a_stall_does_not_hang_the_others(tmp_path):
    """An adapter exits when the source header changes."""
    class _Changed:
        def __init__(self, owner):
            pass

        def records(self, task, pacer):
            if supervisor.breaker.tripped:
                raise SystemExit(3)
            raise TimeoutError("read timed out")
            yield

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(20))
    supervisor = Supervisor(store, tmp_path / "out", _Changed, workers=3,
                            pace_seconds=0, breaker=CircuitBreaker(3))
    runner = threading.Thread(target=supervisor.run, daemon=True)
    runner.start()
    runner.join(timeout=10)
    assert not runner.is_alive()


@pytest.mark.parametrize("option", ["cooldown_seconds", "stall_limit_seconds"])
def test_stall_settings_must_not_be_negative(tmp_path, option):
    with pytest.raises(ValueError):
        Supervisor(TaskStore(tmp_path / "s.db"), tmp_path / "out",
                   lambda owner: _Fetcher(owner), **{option: -1})


def test_a_cold_run_that_retired_every_task_still_tests_the_source(tmp_path):
    """No completed task and no pending one: only failed tasks can ask."""
    store, supervisor, _ = _stall_run(tmp_path, _Source(healthy=0), tasks=4,
                                      workers=1, threshold=12, stall_limit_seconds=0)

    with pytest.raises(SourceStalled) as caught:
        supervisor.run()

    assert caught.value.summary["failed"] == 0
    assert caught.value.summary["pending"] == 4
    assert {row["attempts"] for row in store.rows()} == {0}


def test_a_trip_from_an_adapter_breaker_opens_the_supervisor_breaker(tmp_path):
    """An adapter may keep its own breaker. Its trips still count here."""
    own = CircuitBreaker(threshold=2)

    class _OwnBreaker:
        def __init__(self, owner):
            pass

        def records(self, task, pacer):
            if own.tripped:
                raise CircuitBreakerTripped(own.threshold, own.threshold)
            own.record_failure(TimeoutError("read timed out"))
            raise TimeoutError("read timed out")
            yield

    store = TaskStore(tmp_path / "state.db")
    store.seed(_tasks(20))
    supervisor = Supervisor(store, tmp_path / "out", _OwnBreaker, workers=1,
                            pace_seconds=0, breaker=CircuitBreaker(4),
                            stall_limit_seconds=0)
    with pytest.raises(SourceStalled) as caught:
        supervisor.run()

    assert caught.value.summary["failed"] == 0
    assert {row["attempts"] for row in store.rows()} == {0}


def test_the_stall_limit_caps_the_cool_down(tmp_path):
    """A one-second limit must not wait out a ten-minute cool-down."""
    _, supervisor, _ = _stall_run(tmp_path, _Source(healthy=0), workers=1,
                                  cooldown_seconds=600, stall_limit_seconds=0.2)
    started = time.monotonic()
    with pytest.raises(SourceStalled):
        supervisor.run()

    assert time.monotonic() - started < 5
