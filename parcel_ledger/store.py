"""Durable, single-workspace queue and double-checked, page-level settlement."""

import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .catalog import CATALOGS, SCENARIOS, Outcome, extract

RECOVERABLE_CODES = (429, 503, 504)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, catalog TEXT NOT NULL,
    scenario TEXT NOT NULL, created REAL NOT NULL, finished REAL,
    status TEXT NOT NULL DEFAULT 'queued', deadline REAL NOT NULL);
CREATE TABLE IF NOT EXISTS recovery_jobs (
    parent TEXT NOT NULL PRIMARY KEY REFERENCES jobs(id), child TEXT NOT NULL UNIQUE REFERENCES jobs(id),
    CHECK(parent != child));
CREATE TABLE IF NOT EXISTS pages (
    job TEXT NOT NULL REFERENCES jobs(id), page INTEGER NOT NULL, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, ready REAL NOT NULL, token TEXT, expires REAL,
    code INTEGER, records TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(job,page));
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY, job TEXT NOT NULL, page INTEGER NOT NULL, kind TEXT NOT NULL
    CHECK(kind IN ('hold','charge','release')), at REAL NOT NULL, UNIQUE(job,page,kind),
    FOREIGN KEY(job,page) REFERENCES pages(job,page));
CREATE UNIQUE INDEX IF NOT EXISTS one_settlement ON ledger(job,page) WHERE kind!='hold';
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), page INTEGER,
    at REAL NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_by_job ON events(job,seq);
CREATE INDEX IF NOT EXISTS queue_ready ON pages(status,ready);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created);
"""


def event(db, job, at, kind, note, page=None):
    db.execute(
        "INSERT INTO events(job,page,at,kind,note) VALUES(?,?,?,?,?)",
        (job, page, at, kind, note),
    )


class Fault(Exception):
    def __init__(self, code, status, action, retry_after=None, *, job_id=None):
        super().__init__(action)
        self.detail = {"code": code, "action": action}
        self.status = status
        if job_id is not None:
            self.detail["job_id"] = job_id
        if retry_after is not None:
            self.detail["retry_after_seconds"] = retry_after


class Store:
    def __init__(
        self,
        path,
        *,
        clock=time.time,
        credits=240,
        rate=8,
        lease=12,
        deadline=90,
        attempts=3,
    ):
        self.path = str(path)
        self.clock, self.credits, self.rate = clock, credits, rate
        self.lease, self.deadline, self.attempts = lease, deadline, attempts
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def wallet(self, db):
        counts = dict(
            db.execute("SELECT kind,count(*) FROM ledger GROUP BY kind").fetchall()
        )
        reserved = counts.get("hold", 0)
        charged, released = counts.get("charge", 0), counts.get("release", 0)
        return {
            "available": self.credits - reserved + released,
            "held": reserved - charged - released,
            "charged": charged,
            "released": released,
        }

    def submit(self, catalog, scenario, key):
        if catalog not in CATALOGS or scenario not in SCENARIOS:
            raise Fault(
                "unknown_fixture",
                422,
                "Use list_catalogs for available catalog and scenario IDs.",
            )
        return self._submit(key, catalog, scenario)

    def recover(self, parent, key):
        return self._submit(key, None, None, parent=parent)

    def _submit(self, key, catalog, scenario, *, parent=None):
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", key):
            raise Fault(
                "invalid_request_key",
                422,
                "Supply 1–96 letters, digits, dots, colons, underscores or hyphens.",
            )
        with self.connection(True) as db:
            now = self.clock()
            if parent is not None:
                source = db.execute(
                    "SELECT * FROM jobs WHERE id=?", (parent,)
                ).fetchone()
                if not source:
                    raise Fault("not_found", 404, "Check the source receipt ID.")
                catalog, scenario = source["catalog"], source["scenario"]
            existing = db.execute(
                """SELECT j.id, j.catalog, j.scenario, r.parent FROM jobs j
                LEFT JOIN recovery_jobs r ON r.child=j.id WHERE j.request_key=?""",
                (key,),
            ).fetchone()
            if existing:
                if (existing["catalog"], existing["scenario"], existing["parent"]) != (
                    catalog,
                    scenario,
                    parent,
                ):
                    raise Fault(
                        "idempotency_conflict",
                        409,
                        "Use a new request key for different job inputs.",
                    )
                return {"id": existing["id"], "replayed": True}
            if parent is None:
                page_numbers = range(1, CATALOGS[catalog]["pages"] + 1)
            else:
                page_numbers = self._recovery_pages(db, source)
            recent = db.execute(
                "SELECT min(created),count(*) FROM jobs WHERE created>?", (now - 60,)
            ).fetchone()
            if recent[1] >= self.rate:
                raise Fault(
                    "rate_limited",
                    429,
                    "Wait, then retry using the same request key.",
                    max(1, math.ceil(recent[0] + 60 - now)),
                )
            pages = len(page_numbers)
            if self.wallet(db)["available"] < pages:
                raise Fault(
                    "insufficient_credits",
                    402,
                    f"This request needs {pages} available credits.",
                )
            job = "pl_" + uuid.uuid4().hex[:12]
            db.execute(
                "INSERT INTO jobs(id,request_key,catalog,scenario,created,deadline) VALUES(?,?,?,?,?,?)",
                (job, key, catalog, scenario, now, now + self.deadline),
            )
            if parent is not None:
                db.execute(
                    "INSERT INTO recovery_jobs(parent,child) VALUES(?,?)", (parent, job)
                )
                event(
                    db,
                    job,
                    now,
                    "recovery_started",
                    f"Recovery of {parent}, pages "
                    + ", ".join(str(number) for number in page_numbers)
                    + ".",
                )
            for number in page_numbers:
                db.execute(
                    "INSERT INTO pages(job,page,status,ready) VALUES(?,?,'queued',?)",
                    (job, number, now),
                )
                db.execute(
                    "INSERT INTO ledger(job,page,kind,at) VALUES(?,?,'hold',?)",
                    (job, number, now),
                )
            event(
                db,
                job,
                now,
                "reserved",
                "1 credit held for 1 catalog page."
                if pages == 1
                else f"{pages} credits held for {pages} catalog pages.",
            )
            return {"id": job, "replayed": False}

    @staticmethod
    def _recovery_pages(db, source):
        parent = source["id"]
        if source["finished"] is None:
            raise Fault("job_running", 409, "Wait for the source receipt to finish.", 1)
        linked = db.execute(
            "SELECT child FROM recovery_jobs WHERE parent=?", (parent,)
        ).fetchone()
        if linked:
            raise Fault(
                "recovery_exists",
                409,
                "Open the existing recovery receipt.",
                job_id=linked["child"],
            )
        page_numbers = [
            page[0]
            for page in db.execute(
                """SELECT page FROM pages
            WHERE job=? AND status='failed' AND code IN (?,?,?) ORDER BY page""",
                (parent, *RECOVERABLE_CODES),
            )
        ]
        if not page_numbers:
            raise Fault(
                "no_retryable_pages",
                409,
                "This job has no failed pages eligible for recovery.",
            )
        return page_numbers

    @staticmethod
    def _finish(db, job, page, now, code, records=()):
        delivered = code == 200
        kind = "charge" if delivered else "release"
        state = "delivered" if delivered else "failed"
        db.execute(
            "UPDATE pages SET status=?,token=NULL,expires=NULL,code=?,records=? WHERE job=? AND page=?",
            (state, code, json.dumps(records), job, page),
        )
        db.execute(
            "INSERT INTO ledger(job,page,kind,at) VALUES(?,?,?,?)",
            (job, page, kind, now),
        )
        note = (
            f"{len(records)} records delivered. 1 credit charged."
            if delivered
            else f"Ended with {code}. 1 credit released."
        )
        event(db, job, now, state, note, page)
        counts = dict(
            db.execute(
                "SELECT status,count(*) FROM pages WHERE job=? GROUP BY status", (job,)
            ).fetchall()
        )
        if not any(counts.get(key) for key in ("queued", "leased", "retrying")):
            status = (
                "complete"
                if not counts.get("failed")
                else ("partial" if counts.get("delivered") else "failed")
            )
            db.execute(
                "UPDATE jobs SET status=?,finished=? WHERE id=?", (status, now, job)
            )
            event(db, job, now, "settled", f"Receipt closed as {status}.")

    def claim(self, only_job=None):
        # Each write transaction is short. Source I/O happens outside the lease transaction.
        with self.connection(True) as db:
            now = self.clock()
            overdue = db.execute(
                """SELECT p.* FROM pages p JOIN jobs j ON j.id=p.job
                WHERE p.status IN ('queued','leased','retrying') AND (? IS NULL OR p.job=?)
                AND (j.deadline<=? OR (p.status='leased' AND p.expires<=? AND p.attempts>=?))""",
                (only_job, only_job, now, now, self.attempts),
            ).fetchall()
            for page in overdue:
                self._finish(db, page["job"], page["page"], now, 504)
            row = db.execute(
                """SELECT p.*,j.catalog,j.scenario,r.parent FROM pages p JOIN jobs j ON p.job=j.id
                LEFT JOIN recovery_jobs r ON r.child=j.id
                WHERE (? IS NULL OR p.job=?) AND ((p.status IN ('queued','retrying') AND p.ready<=?)
                    OR (p.status='leased' AND p.expires<=?))
                ORDER BY p.ready,j.created,p.page LIMIT 1""",
                (only_job, only_job, now, now),
            ).fetchone()
            if not row:
                return None
            token = uuid.uuid4().hex
            job, page, attempt = row["job"], row["page"], row["attempts"] + 1
            if row["status"] == "leased":
                event(
                    db,
                    job,
                    now,
                    "recovered",
                    "Worker lease expired. Claim transferred.",
                    page,
                )
            db.execute(
                "UPDATE pages SET status='leased',token=?,expires=?,attempts=? WHERE job=? AND page=?",
                (token, now + self.lease, attempt, job, page),
            )
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
            event(db, job, now, "claimed", f"Worker claimed attempt {attempt}.", page)
            return {
                "job": job,
                "page": page,
                "token": token,
                "attempt": attempt,
                "catalog": row["catalog"],
                "scenario": row["scenario"],
                "recovery": row["parent"] is not None,
            }

    def acknowledge(self, claim, result):
        with self.connection(True) as db:
            now = self.clock()
            job, page = claim["job"], claim["page"]
            current = db.execute(
                """SELECT p.*,j.deadline FROM pages p JOIN jobs j ON j.id=p.job
                                   WHERE p.job=? AND p.page=?""",
                (job, page),
            ).fetchone()
            if (
                not current
                or current["token"] != claim["token"]
                or current["expires"] <= now
            ):
                return False
            if current["deadline"] <= now:
                self._finish(db, job, page, now, 504)
            elif result.code in (429, 503) and current["attempts"] < self.attempts:
                delay = max(2 ** (current["attempts"] - 1), result.retry_after)
                db.execute(
                    "UPDATE pages SET status='retrying',ready=?,token=NULL,expires=NULL,code=? WHERE job=? AND page=?",
                    (now + delay, result.code, job, page),
                )
                event(
                    db,
                    job,
                    now,
                    "retry",
                    f"Origin returned {result.code}. Retry in {delay:g}s.",
                    page,
                )
            else:
                self._finish(db, job, page, now, result.code, result.records)
            return True

    def step(self, only_job=None):
        claim = self.claim(only_job)
        if claim is None:
            return False
        try:
            result = extract(
                claim["catalog"],
                claim["page"],
                claim["scenario"],
                claim["attempt"],
                recovery=claim["recovery"],
            )
        except (OSError, ValueError, KeyError):
            result = Outcome(422)
        self.acknowledge(claim, result)
        return True

    def receipt(self, job):
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if not row:
                raise Fault(
                    "not_found", 404, "List recent runs or check the receipt ID."
                )
            data = dict(row)
            lineage = db.execute(
                """WITH RECURSIVE chain(id,depth) AS (
                    SELECT ?,0 UNION ALL SELECT r.parent,c.depth+1 FROM chain c JOIN recovery_jobs r ON r.child=c.id
                ) SELECT id AS root_id, depth AS generation,
                (SELECT parent FROM recovery_jobs WHERE child=?) AS parent_id,
                (SELECT child FROM recovery_jobs WHERE parent=?) AS child_id FROM chain ORDER BY depth DESC LIMIT 1""",
                (job, job, job),
            ).fetchone()
            data["recovery"] = dict(lineage)
            pages = [
                dict(r)
                for r in db.execute(
                    "SELECT page,status,attempts,code,records FROM pages WHERE job=? ORDER BY page",
                    (job,),
                )
            ]
            for page in pages:
                page["records"] = json.loads(page["records"])
                page["source"] = f"fixture://{row['catalog']}/page/{page['page']}"
                if page["status"] == "delivered":
                    advice = ("consume", "Use the returned product records.")
                elif page["status"] != "failed":
                    advice = ("poll", "Wait for the worker and poll the receipt.")
                elif page["code"] == 410:
                    advice = (
                        "update_source",
                        "Update the removed source URL before retrying.",
                    )
                elif page["code"] == 504:
                    advice = (
                        "review_retry",
                        "Check the worker deadline before recovering this page.",
                    )
                elif page["code"] in RECOVERABLE_CODES:
                    advice = (
                        "review_retry",
                        "Recover this page after the source is available.",
                    )
                else:
                    advice = (
                        "inspect_source",
                        "Review the source document and extraction contract.",
                    )
                page["resolution"] = {"action": advice[0], "reason": advice[1]}
            entries = [
                dict(r)
                for r in db.execute(
                    "SELECT seq,page,kind,at FROM ledger WHERE job=? ORDER BY seq",
                    (job,),
                )
            ]
            totals = {
                k: sum(x["kind"] == k for x in entries)
                for k in ("hold", "charge", "release")
            }
            data.update(
                pages=pages,
                ledger=entries,
                totals=totals,
                name=CATALOGS[data["catalog"]]["name"],
                events=[
                    dict(r)
                    for r in db.execute(
                        "SELECT seq,page,kind,at,note FROM events WHERE job=? ORDER BY seq",
                        (job,),
                    )
                ],
            )
            data["poll_after_seconds"] = 0 if row["finished"] is not None else 1
            failed = [page for page in pages if page["status"] == "failed"]
            eligible = []
            if row["finished"] is not None and lineage["child_id"] is None:
                eligible = [p["page"] for p in failed if p["code"] in RECOVERABLE_CODES]
            data["recovery"].update(eligible_pages=eligible, credit_quote=len(eligible))
            if row["finished"] is None:
                action = "Poll this job again in one second."
            elif lineage["child_id"]:
                action = "Open the linked recovery receipt for the new attempts."
            elif eligible:
                label = "page" if len(eligible) == 1 else "pages"
                action = f"Recover {len(eligible)} {label} in a linked job."
            elif not failed:
                action = "Read the product records."
            elif len(failed) == 1:
                page = failed[0]
                action = f"Page {page['page']} returned {page['code']}. {page['resolution']['reason']}"
            else:
                action = f"{len(failed)} pages failed. Check their source errors before retrying."
            data["next_action"] = action
            return data

    def overview(self):
        with self.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                """WITH recent_jobs AS (
                    SELECT * FROM jobs ORDER BY created DESC,id LIMIT 50
                )
                SELECT j.id,j.catalog,j.scenario,j.status,j.created,j.finished,
                count(p.page) AS pages, sum(p.status='delivered') AS delivered,
                CASE WHEN j.finished IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM recovery_jobs r WHERE r.parent=j.id)
                THEN sum(CASE WHEN p.status='failed' AND p.code IN (?,?,?) THEN 1 ELSE 0 END)
                ELSE 0 END AS retryable_count
                FROM recent_jobs j JOIN pages p ON p.job=j.id GROUP BY j.id ORDER BY j.created DESC,j.id""",
                RECOVERABLE_CODES,
            )
            jobs = [dict(r) for r in rows]
            for job in jobs:
                job["name"] = CATALOGS[job["catalog"]]["name"]
            return {
                "jobs": jobs,
                "wallet": self.wallet(db),
                "opening_credits": self.credits,
                "job_count": db.execute("SELECT count(*) FROM jobs").fetchone()[0],
            }
