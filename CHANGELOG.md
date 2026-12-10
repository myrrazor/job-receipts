# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-09

### Added

- Page-by-page credit receipt for catalog import jobs, showing which pages were delivered, which failed, and which simulated credits were charged or released.
- Recovery of failed pages whose final response was a temporary error (HTTP 429, 503, or 504), as a linked job with its own receipt.
- Credit accounting in SQLite: credits are reserved per requested page, a unique index allows each page one charge or one release, and a failed recovery releases its hold.
- Idempotent submissions through an `Idempotency-Key`: an identical replay returns the existing job, and changed input under a used key returns 409.
- Worker retries for 429 and 503 responses with backoff, lease-based page claims, and a job deadline.
- REST API with a local OpenAPI schema, and MCP tools over stdio (`list_catalogs`, `submit_catalog`, `recover_job`, `get_receipt`).
- Browser view of receipts with a Copy curl action for a read-only request for the selected receipt.
- A local demo that reads bundled HTML catalogs for three fictional shops and extracts Product JSON-LD.
