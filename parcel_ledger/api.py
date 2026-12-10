from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .contracts import Desk, ErrorResult, JobLocation, Manifest, Receipt
from .http_boundary import LocalHTTP
from .runtime import catalog_manifest, worker
from .store import Fault, Store


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog: str
    scenario: str = "clean"


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def job_location(result, request):
    location = request.url_for("receipt", job_id=result["id"]).path
    return JSONResponse(
        {**result, "receipt_url": location},
        status_code=200 if result["replayed"] else 201,
        headers={"Location": location},
    )


def create_app(path, *, run_worker=True):
    store = Store(path)
    static = Path(__file__).with_name("static")

    @asynccontextmanager
    async def lifespan(app):
        if run_worker:
            with worker(store):
                yield
        else:
            yield

    app = FastAPI(
        title="job-receipts",
        version="1.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(LocalHTTP)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/assets", StaticFiles(directory=static), name="assets")

    @app.exception_handler(Fault)
    async def fault(request: Request, exc: Fault):
        headers = {}
        if "retry_after_seconds" in exc.detail:
            headers["Retry-After"] = str(exc.detail["retry_after_seconds"])
        return JSONResponse(
            {"error": exc.detail}, status_code=exc.status, headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        issue = exc.errors()[0]
        field = ".".join(str(part) for part in issue["loc"])
        return JSONResponse(
            {"error": {"code": "invalid_input", "action": f"{field}: {issue['msg']}"}},
            status_code=422,
        )

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(static / "index.html")

    @app.get("/v1/catalogs")
    def catalogs() -> Manifest:
        return catalog_manifest()

    @app.get("/v1/desk")
    def overview() -> Desk:
        return store.overview()

    submit_responses = {
        code: {"model": ErrorResult, "description": description}
        for code, description in {
            402: "Insufficient credits",
            403: "Invalid browser origin",
            409: "Different inputs for an existing key",
            413: "Body exceeds 8 KiB",
            415: "Expected application/json",
            422: "Invalid request or catalog ID",
            429: "Rolling submission limit",
        }.items()
    }
    submit_responses[200] = {
        "model": JobLocation,
        "description": "Identical submission replayed",
    }

    @app.post(
        "/v1/jobs",
        status_code=201,
        response_model=JobLocation,
        responses=submit_responses,
    )
    def submit(body: Submission, request: Request, idempotency_key: str = Header()):
        return job_location(
            store.submit(body.catalog, body.scenario, idempotency_key), request
        )

    @app.post(
        "/v1/jobs/{job_id}/recover",
        status_code=201,
        response_model=JobLocation,
        responses={
            **submit_responses,
            404: {"model": ErrorResult},
            409: {
                "model": ErrorResult,
                "description": "Job still running, already recovered, ineligible or key conflict",
            },
        },
    )
    def recover(
        job_id: str,
        body: RecoveryRequest,
        request: Request,
        idempotency_key: str = Header(),
    ):
        return job_location(store.recover(job_id, idempotency_key), request)

    @app.get("/v1/jobs/{job_id}", responses={404: {"model": ErrorResult}})
    def receipt(job_id: str) -> Receipt:
        return store.receipt(job_id)

    return app
