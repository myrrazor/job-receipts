# job-receipts

job-receipts tracks a catalog import page by page. Each page that returns products costs one simulated credit. The worker reads local HTML files for three fictional shops.

## Run locally

Use Python 3.11 or later. Open a terminal in the folder containing `pyproject.toml`.

**macOS or Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m parcel_ledger serve --demo
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m parcel_ledger serve --demo
```

Open [job-receipts](http://127.0.0.1:4314).

## Retry a failed page

1. Select the **Fieldwork Supply** job marked **1 to recover**. Pages 1 and 3 succeeded. Page 2 returned HTTP 503 after three attempts, and the shop removed page 4.
2. Click **Queue recovery · 1 credit**. When the receipt says **Complete**, open **Page 2**. The receipt lists Switchback stool and Camp lantern, with one credit charged for the page.
3. Click **Source receipt**. The original charge is still two credits. **Open recovery** takes you back to the retry.

![Fieldwork Supply receipt with page 2 ready to retry](docs/settlement-desk.png)

Press Ctrl+C in the terminal to stop. Run the same `serve --demo` command from this folder to reopen your saved receipts.

[Reference for the REST API, MCP tools, billing rules, tests and research](docs/reference.md)
