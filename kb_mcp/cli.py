"""kb-mcp ingest | search | status | serve | keys | gmail-auth | gdrive-auth"""

import argparse
import json
import logging
import os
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
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.add_argument("--ingest-every", type=int, default=0, metavar="MINUTES",
                   help="also ingest every configured source on this interval (0: never)")
    p.add_argument("--no-auth", action="store_true",
                   help="allow serving without sign-in on a non-local address (never with real data)")

    sub.add_parser("gmail-auth", help="sign in to Gmail once (opens a browser), read-only")
    sub.add_parser("gdrive-auth", help="sign in to Google Drive once with your account (opens a browser), read-only")
    sub.add_parser("keys", help="print fresh KB_JWT_SIGNING_KEY and KB_STORAGE_ENCRYPTION_KEY for .env")

    args = parser.parse_args(argv)
    os.umask(0o077)   # everything kb-mcp writes (index, sign-in data, tokens) is readable by its owner only
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "keys":
        from .auth import new_keys

        for name, value in new_keys().items():
            print(f"{name}={value}")
        return 0

    settings = Settings.load()
    store = Store(settings.db_path)

    if args.cmd == "gmail-auth":
        from .connectors import gmail

        profile = gmail.service(settings, interactive=True).users().getProfile(userId="me").execute()
        print(f"Gmail signed in ({profile.get('threadsTotal')} threads). Token saved to {settings.gmail_token_path}")
        return 0

    if args.cmd == "gdrive-auth":
        from .connectors import gdrive

        about = gdrive.service(settings, interactive=True).about().get(fields="user(emailAddress)").execute()
        print(f"Google Drive signed in as {about['user']['emailAddress']}. Token saved to {settings.gdrive_token_path}")
        return 0

    if args.cmd == "ingest":
        results = connectors.run(store, settings, args.sources or None)
        if not results:
            print("No source configured. Set KB_FILES_DIR, sign in to Gmail, set SLACK_USER_TOKEN or KB_CLAUDE_CODE=1 (see README).", file=sys.stderr)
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
        return serve(settings, store, args.host, args.port, args.no_auth, args.ingest_every)
    return 2


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def serve(settings: Settings, store: Store, host: str, port: int, no_auth: bool, ingest_every: int = 0) -> int:
    from urllib.parse import urlparse

    import uvicorn

    from .auth import AuthConfigError, build_auth
    from .server import create_server

    try:
        auth, middleware = build_auth(settings)
    except AuthConfigError as exc:
        print(f"kb-mcp: {exc}", file=sys.stderr)
        return 1
    public = settings.base_url is not None or host not in LOOPBACK
    if auth is None and public and not no_auth:
        print("kb-mcp: refusing to serve your data without sign-in on a public address. "
              "Set up sign-in with GitHub, Google or Microsoft (see README), or pass --no-auth for demo data only.",
              file=sys.stderr)
        return 1
    if auth is None:
        print(f"kb-mcp: no sign-in, http://{host}:{port}/mcp is open to anyone who can reach it", file=sys.stderr)

    personal = [s for s in connectors.configured(settings) if s in ("gmail", "claude-code")]
    if auth is not None and personal and (settings.allowed_domains or len(settings.allowed_users) > 1):
        print(f"kb-mcp: warning: everyone allowed to sign in can search {' and '.join(personal)}. "
              "Use a shared mailbox, or keep personal sources on a server only you use.", file=sys.stderr)

    if ingest_every > 0:
        start_ingest_loop(store, settings, ingest_every * 60)

    allowed_hosts = [urlparse(settings.base_url).netloc] if settings.base_url else None
    app = create_server(settings, store, auth=auth, middleware=middleware).http_app(
        path="/mcp", host_origin_protection=True, allowed_hosts=allowed_hosts,
    )
    uvicorn.run(app, host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")
    return 0


def start_ingest_loop(store: Store, settings: Settings, every_s: int) -> None:
    import threading
    import time

    def loop():
        while True:
            try:
                logging.getLogger("kb_mcp").info("ingest: %s", connectors.run(store, settings))
            except Exception:  # noqa: BLE001 - keep serving; the next round retries
                logging.getLogger("kb_mcp").exception("ingest round failed")
            time.sleep(every_s)

    threading.Thread(target=loop, name="ingest", daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
