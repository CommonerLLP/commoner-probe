"""Tests for runlog: provenance log that ties records to apparatus.

Coverage rationale: this module is the load-bearing piece for the
"categories travel with records" property (Suchman / Power). If
`topic_hash` is unstable, or secrets leak through `classifier_config`,
or `_runs.jsonl` is malformed, that property quietly fails. These
tests pin those down.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from commoner_probe.runlog import RunLog, _redact, topic_hash


class RedactTests(unittest.TestCase):
    def test_redacts_known_secret_keys(self):
        out = _redact({"api_key": "sk-real", "model": "x", "token": "t"})
        self.assertEqual(out["api_key"], "<redacted>")
        self.assertEqual(out["token"], "<redacted>")
        self.assertEqual(out["model"], "x")

    def test_redacts_recursively_through_nested_structures(self):
        config = {
            "members": [
                {"mode": "llm", "api_key": "sk-leaky"},
                {"mode": "regex"},
            ],
            "outer": {"Authorization": "Bearer x"},  # case-insensitive match
        }
        out = _redact(config)
        self.assertEqual(out["members"][0]["api_key"], "<redacted>")
        self.assertEqual(out["members"][1], {"mode": "regex"})
        self.assertEqual(out["outer"]["Authorization"], "<redacted>")


class TopicHashTests(unittest.TestCase):
    def test_same_bytes_yield_same_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "t.json"
            p.write_text('{"name":"x"}', encoding="utf-8")
            self.assertEqual(topic_hash(p), topic_hash(p))

    def test_whitespace_only_edits_change_the_hash(self):
        """Power: every variation of the apparatus is a different apparatus."""
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.json"
            b = Path(tmp) / "b.json"
            a.write_text('{"name":"x"}', encoding="utf-8")
            b.write_text('{"name": "x"}', encoding="utf-8")  # one extra space
            self.assertNotEqual(topic_hash(a), topic_hash(b))

    def test_hash_format_is_prefixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "t.json"
            p.write_text("x", encoding="utf-8")
            self.assertTrue(topic_hash(p).startswith("sha256:"))


class RunLogTests(unittest.TestCase):
    def _profile(self, tmp: str) -> Path:
        path = Path(tmp) / "topic.json"
        path.write_text('{"name":"demo"}', encoding="utf-8")
        return path

    def test_start_finish_appends_one_record_with_expected_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            run_id = log.start(
                kind="committee_report",
                scope={"house": "ls"},
                topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex",
                classifier_config={},
            )
            log.finish(added=3)
            lines = (Path(tmp) / "_runs.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["run_id"], run_id)
        self.assertEqual(rec["kind"], "committee_report")
        self.assertEqual(rec["added"], 3)
        self.assertEqual(rec["scope"]["house"], "ls")
        self.assertTrue(rec["topic_hash"].startswith("sha256:"))
        self.assertEqual(rec["classifier_mode"], "regex")
        self.assertIn("started_at", rec)
        self.assertIn("ended_at", rec)
        self.assertIn("elapsed_ms", rec)
        self.assertEqual(rec["errors"], [])

    def test_two_runs_append_two_lines_with_distinct_run_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            ids = []
            for _ in range(2):
                ids.append(
                    log.start(
                        kind="committee_report",
                        scope={},
                        topic_name="demo",
                        topic_path=self._profile(tmp),
                        classifier_mode="regex",
                        classifier_config={},
                    )
                )
                log.finish(added=0)
            lines = (Path(tmp) / "_runs.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(set(ids)), 2)

    def test_classifier_config_is_redacted_in_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="committee_report",
                scope={},
                topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="llm",
                classifier_config={"endpoint": "http://x", "api_key": "sk-leaky"},
            )
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(rec["classifier_config_redacted"]["api_key"], "<redacted>")
        self.assertEqual(rec["classifier_config_redacted"]["endpoint"], "http://x")

    def test_record_error_appears_in_finished_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="committee_report",
                scope={},
                topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex",
                classifier_config={},
            )
            log.record_error(where="ls/finance", exc=ValueError("bad data"))
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(rec["errors"], [{"where": "ls/finance", "error": "ValueError: bad data"}])

    def test_finish_without_start_is_a_noop(self):
        """Defensive: ensure stray finish() does not crash or write."""
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.finish(added=99)  # no start
            self.assertFalse((Path(tmp) / "_runs.jsonl").exists())


class RecordBucketTests(unittest.TestCase):
    """Per-bucket telemetry — surfaced by 2026-05-08 user audit.

    Without per-bucket attempt records, an empty-result crawl is
    indistinguishable from "API returned no rows" vs "all rows filtered
    by date" vs "all rows already in seen." Audit trail must
    distinguish.
    """

    def _profile(self, tmp: str) -> Path:
        path = Path(tmp) / "topic.json"
        path.write_text('{"name":"demo"}', encoding="utf-8")
        return path

    def test_record_bucket_appends_to_active_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="qa", scope={}, topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex", classifier_config={},
            )
            log.record_bucket(
                kind="ls_qa", group="smuggling", query="DRI",
                ministry="FINANCE", raw_returned=47,
                after_date_filter=0, kept=0, skipped_seen=0,
                elapsed_ms=850, error=None,
            )
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(len(rec["bucket_attempts"]), 1)
        bucket = rec["bucket_attempts"][0]
        self.assertEqual(bucket["query"], "DRI")
        self.assertEqual(bucket["ministry"], "FINANCE")
        self.assertEqual(bucket["raw_returned"], 47)
        self.assertEqual(bucket["after_date_filter"], 0)
        self.assertEqual(bucket["kept"], 0)
        self.assertIsNone(bucket["error"])

    def test_multiple_record_bucket_calls_aggregate(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="qa", scope={}, topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex", classifier_config={},
            )
            for i in range(3):
                log.record_bucket(query=f"q{i}", raw_returned=i * 10)
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(len(rec["bucket_attempts"]), 3)
        self.assertEqual([b["query"] for b in rec["bucket_attempts"]], ["q0", "q1", "q2"])

    def test_record_bucket_without_start_is_a_noop(self):
        """Defensive: stray record_bucket calls don't crash."""
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.record_bucket(query="orphan", raw_returned=5)
            self.assertFalse((Path(tmp) / "_runs.jsonl").exists())

    def test_record_bucket_carries_error_string_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="qa", scope={}, topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex", classifier_config={},
            )
            log.record_bucket(query="failing", error="ConnectionError: timeout")
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(rec["bucket_attempts"][0]["error"], "ConnectionError: timeout")

    def test_run_without_record_bucket_calls_has_empty_bucket_attempts_list(self):
        """Backwards compat: existing call sites that don't call
        record_bucket still produce well-formed `_runs.jsonl` entries."""
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.start(
                kind="qa", scope={}, topic_name="demo",
                topic_path=self._profile(tmp),
                classifier_mode="regex", classifier_config={},
            )
            log.finish(added=0)
            rec = json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])
        self.assertEqual(rec["bucket_attempts"], [])


class RunStatusTests(unittest.TestCase):
    """Run-level outcome.

    A crawl whose every bucket raised still wrote ``added: 0`` and exited
    0, so a totally-failed run and a genuinely quiet member were the same
    artefact. 1,285 of 1,964 runs in zero-hour's ``census-2026`` carry
    ``added: 0``; none of them could be told apart. ``status`` makes the
    difference testable by the consumer.
    """

    def _profile(self, tmp: str) -> Path:
        path = Path(tmp) / "topic.json"
        path.write_text('{"name":"demo"}', encoding="utf-8")
        return path

    def _run(self, tmp: str, buckets: list[dict], *, errors: int = 0) -> dict:
        log = RunLog(Path(tmp))
        log.start(
            kind="qa", scope={}, topic_name="demo",
            topic_path=self._profile(tmp),
            classifier_mode="regex", classifier_config={},
        )
        for b in buckets:
            log.record_bucket(**b)
        for i in range(errors):
            log.record_error(where=f"w{i}", exc=ValueError("boom"))
        self.status = log.finish(added=0)
        self.log = log
        return json.loads((Path(tmp) / "_runs.jsonl").read_text().splitlines()[0])

    def test_every_bucket_errored_is_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [
                {"query": "a", "error": "ConnectionError: timeout"},
                {"query": "b", "error": "ConnectionError: timeout"},
            ])
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(self.status, "failed")

    def test_some_buckets_errored_is_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [
                {"query": "a", "error": "ConnectionError: timeout"},
                {"query": "b", "error": None},
            ])
        self.assertEqual(rec["status"], "partial")

    def test_no_bucket_errored_is_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [{"query": "a", "error": None}, {"query": "b"}])
        self.assertEqual(rec["status"], "complete")

    def test_zero_added_with_clean_buckets_is_still_complete(self):
        """A genuinely quiet member must not read as a broken crawl."""
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [{"query": "a", "raw_returned": 0, "error": None}])
        self.assertEqual(rec["status"], "complete")
        self.assertEqual(rec["added"], 0)

    def test_clean_buckets_with_a_failed_file_is_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [{"query": "a", "error": None}], errors=1)
        self.assertEqual(rec["status"], "partial")

    def test_no_buckets_but_recorded_errors_is_failed(self):
        """Crawlers that never call record_bucket still report honestly."""
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [], errors=1)
        self.assertEqual(rec["status"], "failed")

    def test_no_buckets_and_no_errors_is_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = self._run(tmp, [])
        self.assertEqual(rec["status"], "complete")

    def test_statuses_accumulate_across_runs_on_one_log(self):
        """A sansad invocation finishes one run per house; the command's
        exit code has to see both."""
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            for buckets in ([{"query": "a"}], [{"query": "b", "error": "x"}]):
                log.start(
                    kind="qa", scope={}, topic_name="demo",
                    topic_path=self._profile(tmp),
                    classifier_mode="regex", classifier_config={},
                )
                for b in buckets:
                    log.record_bucket(**b)
                log.finish(added=0)
            self.assertEqual(log.statuses, ["complete", "failed"])

    def test_finish_without_start_returns_empty_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            self.assertEqual(log.finish(added=1), "")
            self.assertEqual(log.statuses, [])


if __name__ == "__main__":
    unittest.main()


class LegacyAndTypedApiTests(unittest.TestCase):
    """status must not break `validate` on corpora written before it existed,
    and must not vanish through the typed API (Codex, PR #73)."""

    def test_a_legacy_run_row_without_status_still_validates(self):
        jsonschema = __import__("pytest").importorskip("jsonschema")
        from commoner_probe import schemas

        legacy = {
            "run_id": "a" * 32, "kind": "qa", "scope": {}, "topic_name": "t",
            "topic_path": "", "topic_hash": "sha256:unknown", "classifier_mode": "",
            "classifier_config_redacted": {}, "tool_version": "0.8.0",
            "started_at": "2026-01-01T00:00:00", "added": 0,
            "errors": [], "bucket_attempts": [], "elapsed_ms": 1.0,
        }
        jsonschema.validate(legacy, schemas.load("runs"))

    def test_status_survives_the_typed_record_api(self):
        from commoner_probe.records import RunRecord

        rec = RunRecord.from_dict({
            "run_id": "a" * 32, "kind": "qa", "scope": {}, "topic_name": "t",
            "topic_path": "", "topic_hash": "sha256:unknown", "classifier_mode": "",
            "classifier_config_redacted": {}, "tool_version": "0.9.0",
            "started_at": "2026-01-01T00:00:00", "added": 0, "status": "failed",
        })
        self.assertEqual(rec.status, "failed")

    def test_a_legacy_run_record_has_status_none(self):
        from commoner_probe.records import RunRecord

        rec = RunRecord.from_dict({
            "run_id": "a" * 32, "kind": "qa", "scope": {}, "topic_name": "t",
            "topic_path": "", "topic_hash": "sha256:unknown", "classifier_mode": "",
            "classifier_config_redacted": {}, "tool_version": "0.8.0",
            "started_at": "2026-01-01T00:00:00", "added": 0,
        })
        self.assertIsNone(rec.status, "absent means unaudited, not clean")


class PositionalCompatibilityTests(unittest.TestCase):
    """New optional fields go LAST (Codex, PR #78).

    Inserting `status` ahead of `errors` silently reassigned every positional
    argument after it — a caller passing an errors list positionally got it
    bound to `status`, with no exception anywhere.
    """

    def test_new_fields_are_appended_not_inserted(self):
        import dataclasses

        from commoner_probe.records import (
            AnswerNevaQaResponse,
            NevaDistrictRowRecord,
            RunRecord,
        )

        for cls, newest in (
            (RunRecord, "status"),
            (AnswerNevaQaResponse, "text_source"),
            (NevaDistrictRowRecord, "text_source"),
        ):
            names = [f.name for f in dataclasses.fields(cls)]
            self.assertEqual(names[-1], newest, f"{cls.__name__}: {newest} must be last")

    def test_the_pre_status_positional_signature_still_binds_correctly(self):
        from commoner_probe.records import RunRecord

        rec = RunRecord(
            "a" * 32, "qa", {}, "t", "", "sha256:unknown", "", {}, "0.8.0",
            "2026-01-01T00:00:00", 3,
            [{"where": "w", "error": "E: x"}],      # errors, positionally
        )
        self.assertEqual(rec.errors, [{"where": "w", "error": "E: x"}])
        self.assertIsNone(rec.status)
