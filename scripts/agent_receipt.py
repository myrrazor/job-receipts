"""Run a real MCP client against an independent stdio server and print its receipt."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def demo(database, request_key, recover=False):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "parcel_ledger", "mcp", "--db", str(database.resolve())],
    )
    async with (
        stdio_client(server) as (read, write),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
        listed = await client.list_tools()
        print("Connected tools  " + ", ".join(tool.name for tool in listed.tools))

        async def call(name, arguments):
            result = await client.call_tool(name, arguments)
            if result.isError:
                raise RuntimeError(result.content[0].text)
            return json.loads(result.content[0].text)

        inputs = {
            "catalog": "fieldwork",
            "scenario": "interrupted" if recover else "mixed",
            "request_key": request_key,
        }
        opened = await call("submit_catalog", inputs)
        replay = await call("submit_catalog", inputs)
        assert opened["id"] == replay["id"] and replay["replayed"]
        print(f"Request replay   Same receipt {opened['id']}")

        async def wait_for_receipt(job_id):
            async with asyncio.timeout(110):
                while True:
                    current = await call("get_receipt", {"job_id": job_id})
                    if current["finished"] is not None:
                        return current
                    await asyncio.sleep(current["poll_after_seconds"])

        receipt = await wait_for_receipt(opened["id"])
        print_receipt(receipt)
        if recover:
            child = receipt["recovery"]["child_id"]
            if child is None:
                print("Recoverable pages:", receipt["recovery"]["eligible_pages"])
                recovery = await call(
                    "recover_job",
                    {"job_id": receipt["id"], "request_key": "repair-" + receipt["id"]},
                )
                child = recovery["id"]
            recovered = await wait_for_receipt(child)
            print(f"Recovery {child} of {recovered['recovery']['parent_id']}")
            print_receipt(recovered)


def print_receipt(receipt):
    print(f"\n{receipt['name']}  /  {receipt['status'].upper()}")
    for page in receipt["pages"]:
        print(
            f"Page {page['page']}  {page['status']:<10} "
            f"{page['attempts']} attempt(s)  {len(page['records'])} product(s)  "
            f"{page['resolution']['action']}"
        )
    summary = receipt["totals"]
    print(
        f"Credits  {summary['hold']} reserved · {summary['charge']} charged · {summary['release']} released"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".parcel/jobs.sqlite"))
    parser.add_argument("--key")
    parser.add_argument(
        "--recover",
        action="store_true",
        help="Run and recover one interrupted catalog page.",
    )
    args = parser.parse_args()
    key = args.key or (
        "catalog-recovery-v1" if args.recover else "catalog-fieldwork-v1"
    )
    asyncio.run(demo(args.db, key, args.recover))
