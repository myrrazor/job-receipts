"""Public result shapes shared by REST and MCP."""

from typing import Literal

from typing_extensions import NotRequired, TypedDict


class Product(TypedDict):
    sku: str
    product: str
    currency: str
    price_minor: int


class Resolution(TypedDict):
    action: Literal[
        "consume", "poll", "update_source", "review_retry", "inspect_source"
    ]
    reason: str


class Page(TypedDict):
    page: int
    status: Literal["queued", "leased", "retrying", "delivered", "failed"]
    attempts: int
    code: int | None
    records: list[Product]
    source: str
    resolution: Resolution


class Entry(TypedDict):
    seq: int
    page: int
    kind: Literal["hold", "charge", "release"]
    at: float


class Event(TypedDict):
    seq: int
    page: int | None
    at: float
    kind: str
    note: str


class Totals(TypedDict):
    hold: int
    charge: int
    release: int


class Job(TypedDict):
    id: str
    created: float
    finished: float | None
    catalog: str
    scenario: str
    name: str
    status: Literal["queued", "running", "complete", "partial", "failed"]


class Recovery(TypedDict):
    root_id: str
    generation: int
    parent_id: str | None
    child_id: str | None
    eligible_pages: list[int]
    credit_quote: int


class Receipt(Job):
    recovery: Recovery
    request_key: str
    deadline: float
    pages: list[Page]
    ledger: list[Entry]
    events: list[Event]
    totals: Totals
    poll_after_seconds: int
    next_action: str


class RunSummary(Job):
    retryable_count: int
    pages: int
    delivered: int


class Desk(TypedDict):
    jobs: list[RunSummary]
    wallet: dict[str, int]
    opening_credits: int
    job_count: int


class Catalog(TypedDict):
    id: str
    name: str
    collection: str
    pages: int


class Manifest(TypedDict):
    catalogs: list[Catalog]
    scenarios: dict[str, str]
    credits_per_delivered_page: int


class SubmissionResult(TypedDict):
    id: str
    replayed: bool


class JobLocation(SubmissionResult):
    receipt_url: str


class ErrorDetail(TypedDict):
    code: str
    action: str
    retry_after_seconds: NotRequired[int]
    job_id: NotRequired[str]


class ErrorResult(TypedDict):
    error: ErrorDetail
