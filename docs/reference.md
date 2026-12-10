# job-receipts reference

Start the demo using the [README](../README.md). Run commands here from the repository root. For `python`, use `.venv/bin/python` on macOS or Linux, or `.\.venv\Scripts\python.exe` in Windows PowerShell.

The demo saves jobs in `.parcel/jobs.sqlite`. To start an empty workspace, run `python -m parcel_ledger serve --db .parcel/empty.sqlite` without `--demo`.

## More example receipts

- The Fieldwork Supply job with a 429 retries after a two-second delay. The [page 2 receipt](recovery-evidence.png) shows both product records.
- In the **Source offline** example, every attempt returns 503. A failed recovery releases its hold. You can start another recovery from the latest receipt.
- Click **Copy curl** to get a GET command for the selected receipt. [Completed one-page recovery](recovery-job.png)

## Try the MCP client

Run `python scripts/agent_receipt.py --recover`. The client starts an MCP server over stdio, replays a submission, and prints the source and recovery receipts. Both jobs appear in the browser when the processes share `.parcel/jobs.sqlite`. Run the command again to reopen the same receipts. Use `--key second-run` for a new source job.

To connect another MCP client, set its command to your environment's Python executable. Supply absolute paths so the server and browser use the same database.

```json
{
  "mcpServers": {
    "job-receipts": {
      "command": "/absolute/path/to/repo/.venv/bin/python",
      "args": ["-m", "parcel_ledger", "mcp", "--db", "/absolute/path/to/repo/.parcel/jobs.sqlite"]
    }
  }
}
```

| Tool | Returns |
| --- | --- |
| `list_catalogs` | Catalog IDs, page counts and prices |
| `submit_catalog` | Job ID and whether the request reused a key |
| `recover_job` | Linked job ID for the eligible pages, with a replay flag |
| `get_receipt` | Records, attempts, source errors, credit entries and polling interval |

The server uses the official Python MCP SDK. [MCP stdio transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio)

## REST API

```sh
curl -si -X POST http://127.0.0.1:4314/v1/jobs \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: catalog-review-01' \
  -d '{"catalog":"fieldwork","scenario":"interrupted"}'
```

Follow the `Location` header to read the receipt. A new job returns 201. An identical submission returns 200. Changing the input while reusing a key returns 409. [Local OpenAPI schema](http://127.0.0.1:4314/openapi.json)

Once the worker finishes, check `recovery.eligible_pages` and `recovery.credit_quote` in its receipt. Replace `<source-id>` with that receipt's ID.

```sh
curl -si -X POST 'http://127.0.0.1:4314/v1/jobs/<source-id>/recover' \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: recovery-01' -d '{}'
```

The server selects only failed pages with a final 429, 503 or 504. Send an empty JSON object. The transaction that creates the job also records its parent and credit holds. A duplicate key returns the existing child. A competing key returns 409 with `error.job_id` pointing to that child. A running source job returns 409 and a `Retry-After` header.

## Queue and billing rules

| Operation | Rule |
| --- | --- |
| Reserve | One SQLite transaction reserves a credit for each requested page. Each workspace starts with 240 credits and allows eight new jobs per rolling minute. Replays bypass this limit. |
| Claim | A worker claims a page for 12 seconds, then reads the source outside the transaction. A new claim changes the token. An expired worker cannot charge the page. |
| Retry | The worker retries 429 and 503 responses up to three attempts, using exponential backoff or the longer source `Retry-After`. A 410 releases the hold. A job deadline ends outstanding work after 90 seconds on the next worker pass. |
| Settle | A transaction saves the records, page state and credit entry together. A unique index allows a page one charge or one release. Available credits equal the opening balance minus all holds plus all releases. |

## Product research

A page-level receipt records which catalog pages were delivered, which failed, and which credits were charged or released. An operator can explain a partial charge from that record, and an agent can skip a page the shop has removed.

GitHub Actions lets operators rerun failed jobs. Here, recovery narrows that choice to billable extraction pages with temporary errors. [GitHub failed-job reruns](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)

Postman lets developers copy a request as a code snippet. **Copy curl** applies that pattern to a read-only request for the selected receipt, without copying credentials. [Postman code snippets](https://learning.postman.com/docs/use/send-requests/create-requests/generate-code-snippets/)

## Tests

```sh
python -m pip install -e '.[test]'
python -m unittest discover -s tests -v
```

Tests race 20 recovery requests against one receipt, interrupt a transaction during billing, and restart a worker with an outstanding lease. Other cases cover permanent errors, credit limits, repeated outages and upgrades from an existing database. An independent MCP client also creates a recovery and compares its receipt with the REST response.

To run the browser test and regenerate the screenshots, run these commands. The test retrieves a receipt with the copied command and checks the mobile layout.

```sh
python -m pip install -e '.[capture]'
python -m playwright install chromium
python scripts/capture.py
```

## Demo scope

The worker reads nine bundled HTML files from three fictional shops and extracts Product JSON-LD. Source errors and credits are synthetic. The server binds to loopback and retains receipts in one SQLite database. A shared deployment would need tenant isolation, authentication, retention and write-concurrency testing.

Codex assisted with the research, code, tests and documentation. Firecrawl retrieved the public sources on December 1, 2026.
