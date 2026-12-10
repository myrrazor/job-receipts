import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from parcel_ledger.api import create_app
from parcel_ledger.runtime import seed
from parcel_ledger.store import Store


class ApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "queue.db"
        self.client = TestClient(
            create_app(self.path, run_worker=False), base_url="http://127.0.0.1"
        )
        self.addCleanup(self.client.close)

    def test_http_contract_returns_location_and_replay(self):
        body = {"catalog": "cedar", "scenario": "clean"}
        headers = {"Idempotency-Key": "demo"}
        first = self.client.post("/v1/jobs", json=body, headers=headers)
        self.assertEqual(201, first.status_code)
        self.assertEqual(
            200, self.client.post("/v1/jobs", json=body, headers=headers).status_code
        )
        changed = self.client.post(
            "/v1/jobs", json={**body, "scenario": "outage"}, headers=headers
        )
        self.assertEqual("idempotency_conflict", changed.json()["error"]["code"])
        self.assertEqual(
            "queued", self.client.get(first.headers["location"]).json()["status"]
        )
        self.assertEqual(404, self.client.get("/v1/jobs/missing").status_code)
        self.assertIn(
            "/v1/jobs/{job_id}", self.client.get("/openapi.json").json()["paths"]
        )

    def test_http_local_boundary(self):
        self.assertEqual(
            403,
            self.client.post(
                "/v1/jobs", json={}, headers={"Origin": "https://unrelated.example"}
            ).status_code,
        )
        self.assertEqual(
            415, self.client.post("/v1/jobs", data={"catalog": "cedar"}).status_code
        )
        self.assertEqual(
            413,
            self.client.post(
                "/v1/jobs",
                content=b"x" * 8193,
                headers={"Content-Type": "application/json"},
            ).status_code,
        )
        self.assertEqual(
            400, self.client.get("/", headers={"Host": "unrelated.example"}).status_code
        )
        self.assertIn(
            "frame-ancestors 'none'",
            self.client.get("/").headers["content-security-policy"],
        )

    def test_seed_reuses_ids_and_preserves_settlements(self):
        seed(self.path)
        before = Store(self.path).overview()
        seed(self.path)
        self.assertEqual(before, Store(self.path).overview())

    def test_rate_limit_response_has_retry_after(self):
        for n in range(8):
            self.assertEqual(
                201,
                self.client.post(
                    "/v1/jobs",
                    json={"catalog": "cedar"},
                    headers={"Idempotency-Key": str(n)},
                ).status_code,
            )
        limited = self.client.post(
            "/v1/jobs",
            json={"catalog": "cedar"},
            headers={"Idempotency-Key": "another"},
        )
        self.assertEqual(429, limited.status_code)
        self.assertEqual(
            int(limited.headers["retry-after"]),
            limited.json()["error"]["retry_after_seconds"],
        )


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_handshake_and_shared_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mcp.db"
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "parcel_ledger", "mcp", "--db", str(path)],
            )
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as client,
            ):
                ready = await client.initialize()
                self.assertEqual("job-receipts", ready.serverInfo.name)
                names = {t.name for t in (await client.list_tools()).tools}
                self.assertEqual(
                    {"list_catalogs", "submit_catalog", "get_receipt", "recover_job"},
                    names,
                )
                payload = {"catalog": "cedar", "request_key": "sdk-proof"}
                job = json.loads(
                    (await client.call_tool("submit_catalog", payload)).content[0].text
                )["id"]
                repeat = await client.call_tool("submit_catalog", payload)
                self.assertTrue(json.loads(repeat.content[0].text)["replayed"])
                conflict = await client.call_tool(
                    "submit_catalog", {**payload, "catalog": "tilt"}
                )
                self.assertTrue(conflict.isError)
                self.assertIn("idempotency_conflict", conflict.content[0].text)
                async with asyncio.timeout(10):
                    while True:
                        received = await client.call_tool(
                            "get_receipt", {"job_id": job}
                        )
                        receipt = json.loads(received.content[0].text)
                        if receipt["finished"] is not None:
                            break
                        await asyncio.sleep(0.2)
                self.assertEqual(2, receipt["totals"]["charge"])
                with TestClient(
                    create_app(path, run_worker=False), base_url="http://localhost"
                ) as http:
                    self.assertEqual(receipt, http.get(f"/v1/jobs/{job}").json())

    async def test_recovery_round_trip_with_official_client(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recovery.db"
            seed(path)
            store = Store(path)
            parent = next(
                j["id"]
                for j in store.overview()["jobs"]
                if j["scenario"] == "interrupted"
            )
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "parcel_ledger", "mcp", "--db", str(path)],
            )
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as client,
            ):
                await client.initialize()
                args = {"job_id": parent, "request_key": "sdk-recovery"}
                created = await client.call_tool("recover_job", args)
                self.assertFalse(created.isError)
                child = json.loads(created.content[0].text)["id"]
                repeat = await client.call_tool("recover_job", args)
                self.assertEqual(
                    {"id": child, "replayed": True}, json.loads(repeat.content[0].text)
                )
                conflict = await client.call_tool(
                    "recover_job", {**args, "request_key": "alternate"}
                )
                self.assertTrue(conflict.isError)
                self.assertIn(child, conflict.content[0].text)
                async with asyncio.timeout(10):
                    while True:
                        response = await client.call_tool(
                            "get_receipt", {"job_id": child}
                        )
                        receipt = json.loads(response.content[0].text)
                        if receipt["finished"] is not None:
                            break
                        await asyncio.sleep(0.15)
                self.assertEqual([2], [page["page"] for page in receipt["pages"]])
                self.assertEqual(1, receipt["totals"]["charge"])
                with TestClient(
                    create_app(path, run_worker=False), base_url="http://localhost"
                ) as http:
                    self.assertEqual(receipt, http.get(f"/v1/jobs/{child}").json())
