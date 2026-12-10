import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from parcel_ledger.api import create_app
from parcel_ledger.catalog import Outcome
from parcel_ledger.store import Fault, Store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "receipts.db"
        self.now = 1000
        self.store = Store(self.path, clock=lambda: self.now)
        self.parent = self.store.submit("fieldwork", "interrupted", "original")["id"]
        self.finished = self.finish(self.parent)

    def finish(self, job):
        for _ in range(100):
            self.store.step(job)
            result = self.store.receipt(job)
            if result["finished"] is not None:
                return result
            self.now += 0.5
        self.fail("Job did not finish")

    def test_racing_recovery_keys_create_one_hold(self):
        self.assertEqual([2], self.finished["recovery"]["eligible_pages"])
        self.assertEqual(1, self.finished["recovery"]["credit_quote"])

        def try_key(i):
            try:
                return self.store.recover(self.parent, f"key-{i}")
            except Fault as e:
                return e.detail

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(try_key, range(20)))
        created = [(i, r) for i, r in enumerate(results) if "id" in r]
        self.assertEqual(1, len(created))
        i, child = created[0]
        errors = [r for r in results if "code" in r]
        self.assertTrue(
            all(
                r["code"] == "recovery_exists" and r["job_id"] == child["id"]
                for r in errors
            )
        )
        with ThreadPoolExecutor(max_workers=8) as pool:
            repeats = list(
                pool.map(
                    lambda _: self.store.recover(self.parent, f"key-{i}"), range(12)
                )
            )
        self.assertTrue(
            all(r == {"id": child["id"], "replayed": True} for r in repeats)
        )
        self.assertEqual(1, self.store.overview()["wallet"]["held"])
        self.assertEqual(2, self.store.overview()["job_count"])
        with self.assertRaises(Fault) as cross_operation:
            self.store.submit("fieldwork", "interrupted", f"key-{i}")
        self.assertEqual(
            "idempotency_conflict", cross_operation.exception.detail["code"]
        )

    def test_restart_reclaims_recovery_without_charging_earlier_pages(self):
        child = self.store.recover(self.parent, "recover")["id"]
        abandoned = self.store.claim(child)
        self.assertEqual(2, abandoned["page"])
        self.now += self.store.lease
        self.store = Store(self.path, clock=lambda: self.now)
        result = self.finish(child)
        self.assertFalse(self.store.acknowledge(abandoned, Outcome(410)))
        self.assertEqual([2], [p["page"] for p in result["pages"]])
        self.assertEqual(2, result["pages"][0]["attempts"])
        self.assertEqual({"hold": 1, "charge": 1, "release": 0}, result["totals"])
        self.assertEqual(self.parent, result["recovery"]["parent_id"])
        self.assertEqual(self.parent, result["recovery"]["root_id"])
        self.assertEqual(1, result["recovery"]["generation"])
        source = self.store.receipt(self.parent)
        self.assertEqual(child, source["recovery"]["child_id"])
        for field in ("totals", "ledger", "events", "finished", "pages"):
            self.assertEqual(self.finished[field], source[field])
        self.assertEqual(3, self.store.overview()["wallet"]["charged"])
        self.assertEqual([], source["recovery"]["eligible_pages"])

    def test_partial_write_rolls_back_parent_link_and_holds(self):
        with self.store.connection(True) as db:
            db.execute("""CREATE TRIGGER interrupt_hold BEFORE INSERT ON ledger BEGIN
                           SELECT RAISE(ABORT, 'simulated database error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.recover(self.parent, "recover")
        self.assertEqual(1, self.store.overview()["job_count"])
        self.assertIsNone(self.store.receipt(self.parent)["recovery"]["child_id"])
        with self.store.connection(True) as db:
            db.execute("DROP TRIGGER interrupt_hold")
        self.assertFalse(self.store.recover(self.parent, "recover")["replayed"])

    def test_insufficient_credit_and_quota_leave_recovery_available(self):
        self.store = Store(self.path, clock=lambda: self.now, credits=4)
        blocker = self.store.submit("cedar", "outage", "other")["id"]
        with self.assertRaises(Fault) as poor:
            self.store.recover(self.parent, "affordable-later")
        self.assertEqual(402, poor.exception.status)
        self.finish(blocker)
        self.store = Store(self.path, clock=lambda: self.now, credits=4, rate=1)
        with self.assertRaises(Fault) as limited:
            self.store.recover(self.parent, "affordable-later")
        self.assertEqual(429, limited.exception.status)
        self.assertEqual(
            [2], self.store.receipt(self.parent)["recovery"]["eligible_pages"]
        )
        self.now += 60
        child = self.store.recover(self.parent, "affordable-later")
        self.assertEqual(
            child["id"], self.store.recover(self.parent, "affordable-later")["id"]
        )

    def test_persistent_outage_requires_next_retry_on_latest_receipt(self):
        failed = self.store.submit("cedar", "outage", "persistent")["id"]
        self.finish(failed)
        first = self.store.recover(failed, "try1")["id"]
        self.assertEqual("failed", self.finish(first)["status"])
        with self.assertRaises(Fault) as exists:
            self.store.recover(failed, "try2")
        self.assertEqual(first, exists.exception.detail["job_id"])
        second = self.store.recover(first, "try2")["id"]
        receipt = self.finish(second)
        self.assertEqual(
            (failed, first, 2),
            (
                receipt["recovery"]["root_id"],
                receipt["recovery"]["parent_id"],
                receipt["recovery"]["generation"],
            ),
        )
        self.assertEqual({"hold": 2, "charge": 0, "release": 2}, receipt["totals"])

    def test_existing_database_adds_links_without_rewriting_original_jobs(self):
        with self.store.connection(True) as db:
            db.execute("DROP TABLE recovery_jobs")
        self.store = Store(self.path, clock=lambda: self.now)
        self.assertEqual(self.finished, self.store.receipt(self.parent))
        self.assertFalse(
            self.store.recover(self.parent, "first-after-upgrade")["replayed"]
        )

    def test_http_errors_and_replay_include_followable_receipt(self):
        with TestClient(
            create_app(self.path, run_worker=False), base_url="http://localhost"
        ) as client:
            endpoint = f"/v1/jobs/{self.parent}/recover"

            def recover(key, body=None):
                return client.post(
                    endpoint,
                    json={} if body is None else body,
                    headers={"Idempotency-Key": key},
                )

            self.assertEqual(422, recover("wrong-input", {"pages": [1, 4]}).status_code)
            fresh = recover("from-http")
            self.assertEqual(201, fresh.status_code)
            self.assertEqual(200, recover("from-http").status_code)
            running = client.post(
                fresh.headers["Location"] + "/recover",
                json={},
                headers={"Idempotency-Key": "early"},
            )
            self.assertEqual(409, running.status_code)
            self.assertEqual("job_running", running.json()["error"]["code"])
            self.assertEqual("1", running.headers["Retry-After"])
            child = client.get(fresh.headers["Location"]).json()
            self.assertEqual(self.parent, child["recovery"]["parent_id"])
            self.assertEqual(
                fresh.json()["id"], recover("another-key").json()["error"]["job_id"]
            )
            not_found = client.post(
                "/v1/jobs/missing/recover",
                json={},
                headers={"Idempotency-Key": "missing"},
            )
            self.assertEqual(404, not_found.status_code)

    def test_permanent_source_errors_cannot_create_recovery(self):
        job = self.store.submit("fieldwork", "mixed", "permanent")["id"]
        receipt = self.finish(job)
        self.assertEqual([], receipt["recovery"]["eligible_pages"])
        with self.assertRaises(Fault) as blocked:
            self.store.recover(job, "cannot-recover")
        self.assertEqual("no_retryable_pages", blocked.exception.detail["code"])
