import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="job-receipts local service")
    parser.add_argument("command", choices=["serve", "mcp", "seed"])
    parser.add_argument(
        "--db", default=os.environ.get("PARCEL_DB", ".parcel/jobs.sqlite")
    )
    parser.add_argument("--port", type=int, default=4314)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Load six synthetic receipts before serving.",
    )
    args = parser.parse_args()
    path = Path(args.db).expanduser().resolve()
    if args.command == "seed" or args.demo:
        from .runtime import seed

        seed(path)
    if args.command == "mcp":
        from .mcp_server import serve

        serve(path)
    if args.command == "serve":
        import uvicorn
        from .api import create_app

        uvicorn.run(create_app(path), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
