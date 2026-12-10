import json
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from .contracts import Manifest, Receipt, SubmissionResult
from .runtime import catalog_manifest, worker
from .store import Fault, Store


def serve(path):
    store = Store(path)

    @asynccontextmanager
    async def lifespan(server):
        with worker(store):
            yield {}

    mcp = FastMCP(
        "job-receipts",
        lifespan=lifespan,
        log_level="WARNING",
        instructions="List synthetic catalogs, submit once with a stable request key, then poll the receipt.",
    )

    @mcp.tool()
    def list_catalogs() -> Manifest:
        """List available synthetic ecommerce catalogs, page counts, source incidents and unit price."""
        return catalog_manifest()

    @mcp.tool()
    def submit_catalog(
        catalog: str, request_key: str, scenario: str = "clean"
    ) -> SubmissionResult:
        """Reserve one credit per page and queue a catalog run. Reuse request_key for a safe retry."""
        try:
            return store.submit(catalog, scenario, request_key)
        except Fault as exc:
            raise ToolError(json.dumps(exc.detail)) from exc

    @mcp.tool()
    def recover_job(job_id: str, request_key: str) -> SubmissionResult:
        """Queue only undelivered retryable pages from a settled receipt. Use its recovery credit quote and a stable key."""
        try:
            return store.recover(job_id, request_key)
        except Fault as exc:
            raise ToolError(json.dumps(exc.detail)) from exc

    @mcp.tool()
    def get_receipt(job_id: str) -> Receipt:
        """Get delivered product records, page attempts, credit movements and the next action for a run."""
        try:
            return store.receipt(job_id)
        except Fault as exc:
            raise ToolError(json.dumps(exc.detail)) from exc

    mcp.run(transport="stdio")
