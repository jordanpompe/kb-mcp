"""kb-mcp ingest | search | status | serve"""

import argparse
import json
import logging
import sys

from . import connectors
from .config import Settings
from .store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kb-mcp", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ingest", help="pull new items from your sources into the index")
    p.add_argument("sources", nargs="*", help=f"default: every configured source ({', '.join(connectors.SOURCES)})")

    p = sub.add_parser("search", help="search from the terminal")
    p.add_argument("query")
    p.add_argument("--source")
    p.add_argument("--after")
    p.add_argument("--limit", type=int, default=10)

    sub.add_parser("status", help="items per source and last ingest")

    p = sub.add_parser("serve", help="run the MCP server over HTTP")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.load()
    store = Store(settings.db_path)

    if args.cmd == "ingest":
        results = connectors.run(store, settings, args.sources or None)
        if not results:
            print("No source configured. Set KB_FILES_DIR (see README).", file=sys.stderr)
            return 1
        for name, n in results.items():
            print(f"{name}: {n}" + (" items written" if isinstance(n, int) else ""))
        return 0 if all(isinstance(n, int) for n in results.values()) else 1

    if args.cmd == "search":
        for r in store.search(args.query, source=args.source, after=args.after, limit=args.limit):
            print(f"{r['date'][:10]}  {r['id']}\n  {r['title']}\n  {r['snippet']}\n")
        return 0

    if args.cmd == "status":
        print(json.dumps(store.status(), indent=2))
        return 0

    if args.cmd == "serve":
        from .server import create_server

        create_server(settings, store).run(transport="http", host=args.host, port=args.port, path="/mcp")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
