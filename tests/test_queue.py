import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from parcel_ledger.catalog import Outcome, extract
from parcel_ledger.store import Fault, Store


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "jobs.sqlite"
        self.now = 1_000.0
        self.store = Store(self.path, clock=lambda: self.now)

    def run_to_end(self, job, limit=100):
        for _ in range(limit):
            self.store.step()
            result = self.store.receipt(job)
            if result["finished"] is not None:
                return result
            self.now += 0.5
        self.fail("Worker did not settle the receipt")

    def test_concurrent_replay_reserves_once_and_conflict_is_actionable(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(
                pool.map(
                    lambda _: self.store.submit("fieldwork", "clean", "shared"),
                    range(24),
                )
            )
        self.assertEqual(1, len({r["id"] for r in results}))
        self.assertEqual(1, sum(not r["replayed"] for r in results))
        self.assertEqual(4, self.store.overview()["wallet"]["held"])
        with self.assertRaises(Fault) as caught:
            self.store.submit("tilt", "clean", "shared")
        self.assertEqual(409, caught.exception.status)

    def test_competing_workers_and_duplicate_callbacks_settle_once(self):
        job = self.store.submit("fieldwork", "clean", "test")["id"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = [c for c in pool.map(lambda _: self.store.claim(), range(8)) if c]
            self.assertEqual({1, 2, 3, 4}, {c["page"] for c in claims})
            self.assertEqual(4, len(claims))

            def ack(claim):
                result = extract(
                    claim["catalog"], claim["page"], "clean", claim["attempt"]
                )
                return self.store.acknowledge(claim, result)

            self.assertEqual(4, sum(pool.map(ack, claims * 3)))
        receipt = self.store.receipt(job)
        self.assertEqual({"hold": 4, "charge": 4, "release": 0}, receipt["totals"])
        self.assertEqual("complete", receipt["status"])
        self.assertEqual(9800, receipt["pages"][0]["records"][0]["price_minor"])

    def test_expired_worker_cannot_charge_after_another_process_claims(self):
        self.store.submit("cedar", "clean", "restart")
        claim = self.store.claim()
        self.now += self.store.lease
        reopened = Store(self.path, clock=lambda: self.now)
        successor = reopened.claim()
        self.assertEqual(claim["page"], successor["page"])
        self.assertNotEqual(claim["token"], successor["token"])
        self.assertFalse(self.store.acknowledge(claim, Outcome(410)))
        self.assertTrue(reopened.acknowledge(successor, Outcome(410)))
        self.assertEqual(1, self.store.overview()["wallet"]["released"])

    def test_partial_delivery_preserves_retry_after_and_releases_only_missing_page(
        self,
    ):
        job = self.store.submit("fieldwork", "mixed", "mixed")["id"]
        for _ in range(4):
            self.store.step()
        self.assertIsNone(self.store.claim())
        pending = self.store.receipt(job)
        self.assertEqual("running", pending["status"])
        self.assertEqual("Poll this job again in one second.", pending["next_action"])
        self.now += 1.99
        self.assertIsNone(self.store.claim())
        self.now += 0.02
        self.store.step()
        receipt = self.store.receipt(job)
        self.assertEqual("partial", receipt["status"])
        self.assertIn("Page 4 returned 410", receipt["next_action"])
        self.assertEqual({"hold": 4, "charge": 3, "release": 1}, receipt["totals"])
        self.assertEqual([1, 2, 1, 1], [p["attempts"] for p in receipt["pages"]])
        self.assertEqual(6, sum(len(p["records"]) for p in receipt["pages"]))
        self.assertEqual("update_source", receipt["pages"][3]["resolution"]["action"])
        self.assertEqual(237, self.store.overview()["wallet"]["available"])

    def test_two_page_mixed_source_reports_both_incidents_on_the_last_page(self):
        job = self.store.submit("cedar", "mixed", "small-mixed")["id"]
        receipt = self.run_to_end(job)
        last = receipt["pages"][-1]
        self.assertEqual((2, 410), (last["attempts"], last["code"]))
        self.assertTrue(
            any(e["kind"] == "retry" and e["page"] == 2 for e in receipt["events"])
        )
        self.assertEqual({"hold": 2, "charge": 1, "release": 1}, receipt["totals"])

    def test_exhausted_retries_return_entire_hold(self):
        job = self.store.submit("tilt", "outage", "bad")["id"]
        receipt = self.run_to_end(job)
        self.assertEqual("failed", receipt["status"])
        self.assertTrue(all(p["attempts"] == 3 for p in receipt["pages"]))
        self.assertEqual(
            {"available": 240, "held": 0, "charged": 0, "released": 3},
            self.store.overview()["wallet"],
        )

    def test_execution_and_dispatch_deadlines_release_outstanding_pages(self):
        job = self.store.submit("cedar", "clean", "late")["id"]
        stale = self.store.claim()
        self.now += self.store.deadline
        self.assertIsNone(self.store.claim())
        self.assertFalse(self.store.acknowledge(stale, Outcome(200)))
        self.assertEqual(
            [504, 504], [p["code"] for p in self.store.receipt(job)["pages"]]
        )

    def test_worker_crash_budget_is_bounded(self):
        self.store = Store(self.path, clock=lambda: self.now, lease=1, attempts=2)
        job = self.store.submit("cedar", "clean", "crash")["id"]
        for _ in range(2):
            self.assertIsNotNone(self.store.claim())
            self.assertIsNotNone(self.store.claim())
            self.now += 1
        self.assertIsNone(self.store.claim())
        self.assertEqual(
            {"hold": 2, "charge": 0, "release": 2}, self.store.receipt(job)["totals"]
        )

    def test_concurrent_wallet_cannot_overspend(self):
        self.store = Store(self.path, clock=lambda: self.now, credits=5, rate=50)

        def buy(i):
            try:
                self.store.submit("cedar", "clean", f"unique-{i}")
                return 201
            except Fault as exc:
                return exc.status

        with ThreadPoolExecutor(max_workers=12) as pool:
            outcomes = list(pool.map(buy, range(12)))
        self.assertEqual(2, outcomes.count(201))
        self.assertEqual(10, outcomes.count(402))
        self.assertEqual(
            {"available": 1, "held": 4, "charged": 0, "released": 0},
            self.store.overview()["wallet"],
        )

    def test_rate_limit_shared_by_sessions_and_replay_bypasses_limit(self):
        self.store = Store(self.path, clock=lambda: self.now, rate=1)
        self.store.submit("cedar", "clean", "first")
        self.assertTrue(self.store.submit("cedar", "clean", "first")["replayed"])
        with self.assertRaises(Fault) as caught:
            self.store.submit("cedar", "clean", "second")
        self.assertEqual(60, caught.exception.detail["retry_after_seconds"])
        self.now += 60
        self.assertFalse(self.store.submit("cedar", "clean", "second")["replayed"])

    def test_bad_catalog_and_missing_key_leave_no_hold(self):
        for catalog, key in [("https://invalid.example", "one"), ("cedar", "")]:
            with self.assertRaises(Fault):
                self.store.submit(catalog, "clean", key)
        self.assertEqual(0, self.store.overview()["wallet"]["held"])
