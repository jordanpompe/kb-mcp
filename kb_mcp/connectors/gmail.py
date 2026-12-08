"""Gmail threads, read-only (gmail.readonly scope). One item per thread; quoted history is stripped.

Password resets, login codes and 2FA emails are never indexed. First run: the last 12 months
(KB_GMAIL_FIRST_RUN_DAYS). Later runs: changed threads since the last run, minus a 3-day overlap.
Sign in once with `kb-mcp gmail-auth` (needs `pip install kb-mcp[gmail]`).
"""

import base64
import html
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

from ..config import Settings
from ..safety import is_account_email
from ..store import Store, iso, now_iso, parse_iso
from ._util import local, trunc

NAME = "gmail"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
OVERLAP_DAYS = 3
BATCH = 10          # threads per batch request; with the pause below stays under Gmail's per-user rate limit
PAUSE_S = 1.0

log = logging.getLogger(__name__)


def service(settings: Settings, interactive: bool = False):
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
    except ImportError:
        raise RuntimeError("Gmail needs the extra packages: pip install 'kb-mcp[gmail]'") from None

    token_path = settings.gmail_token_path
    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES) if token_path.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(token_path, creds)
        except RefreshError:
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("Gmail is not signed in (or the sign-in expired): run `kb-mcp gmail-auth`")
        client_file = settings.google_credentials_path
        if not client_file.exists():
            raise RuntimeError(f"put your Google OAuth client file (Desktop app) at {client_file} (see README)")
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES).run_local_server(port=0)
        _save_token(token_path, creds)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _save_token(path, creds):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(creds.to_json())


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _html_to_text(markup: str) -> str:
    p = _HTMLText()
    p.feed(markup)
    return html.unescape("".join(p.parts))


def _walk(part):
    yield part
    for p in part.get("parts") or []:
        yield from _walk(p)


def body_text(payload: dict) -> str:
    plain, rich = [], []
    for p in _walk(payload):
        data = (p.get("body") or {}).get("data")
        if not data or p.get("filename"):
            continue
        text = base64.urlsafe_b64decode(data + "===").decode("utf-8", "replace")
        if p.get("mimeType") == "text/plain":
            plain.append(text)
        elif p.get("mimeType") == "text/html":
            rich.append(text)
    if plain:
        return "\n".join(plain)
    return _html_to_text("\n".join(rich)) if rich else ""


QUOTE_START = re.compile(
    r"^(?:On [^\n]{0,200}\n?[^\n]{0,200}wrote:|Le [^\n]{0,200}\n?[^\n]{0,200}a écrit\s?:"
    r"|-{2,}\s*(?:Original Message|Message d'origine)\s*-{2,}|_{10,}\s*\n(?:From|De)\s?:)",
    re.M | re.I,
)


def strip_quoted(text: str) -> str:
    """Drop the quoted history under a reply: each message of the thread is in the item already."""
    m = QUOTE_START.search(text)
    if m and m.start() > 0:
        text = text[: m.start()]
    lines = [ln.rstrip() for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _headers(msg: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers", [])}


def thread_item(th: dict) -> dict | None:
    """A Gmail thread (format=full) -> put_item kwargs, or None when it must not be indexed."""
    msgs = th.get("messages") or []
    if not msgs:
        return None
    subject = _headers(msgs[0]).get("subject") or "(no subject)"
    first_body = strip_quoted(body_text(msgs[0].get("payload") or {})) or msgs[0].get("snippet", "")
    if is_account_email(subject, " ".join(m.get("snippet", "") for m in msgs) + " " + first_body[:2000]):
        return None
    parts, people, labels, last_dt = [], [], set(), None
    for m in msgs:
        h = _headers(m)
        labels.update(m.get("labelIds") or [])
        dt = datetime.fromtimestamp(int(m["internalDate"]) / 1000, timezone.utc)
        last_dt = max(last_dt, dt) if last_dt else dt
        sender = h.get("from", "")
        if sender and sender not in people:
            people.append(sender)
        cc = f"\nCc: {h['cc']}" if h.get("cc") else ""
        body = strip_quoted(body_text(m.get("payload") or {})) or m.get("snippet", "")
        parts.append(f"From: {sender}\nTo: {h.get('to', '')}{cc}\nDate: {local(dt)}\n\n{body}")
    return {
        "ts": iso(last_dt),
        "title": subject,
        "text": f"Subject: {subject}\n\n" + "\n\n-----\n\n".join(parts),
        "head": (f"Email thread, {len(msgs)} messages, {local(last_dt)}. From: {', '.join(people[:5])}\n"
                 f"{trunc(first_body, 1500)}"),
        "metadata": {"url": f"https://mail.google.com/mail/u/0/#all/{th['id']}", "thread_id": th["id"],
                     "participants": people[:10], "messages": len(msgs), "labels": sorted(labels)},
    }


def _fetch_threads(svc, ids):
    from googleapiclient.errors import HttpError

    got, failed = {}, []

    def done(request_id, response, exception):
        if exception is None:
            got[request_id] = response
        else:
            failed.append(request_id)

    batch = svc.new_batch_http_request(callback=done)
    for tid in ids:
        batch.add(svc.users().threads().get(userId="me", id=tid, format="full"), request_id=tid)
    batch.execute()
    still_failed = []
    for tid in failed:  # usually rate limits: retry one by one with backoff
        try:
            got[tid] = svc.users().threads().get(userId="me", id=tid, format="full").execute(num_retries=5)
        except HttpError as e:
            if e.resp.status == 404:  # deleted since it was listed
                continue
            log.warning("gmail thread %s failed, will retry next run: %s", tid, e.resp.status)
            still_failed.append(tid)
    return got, still_failed


def ingest(store: Store, settings: Settings, svc=None) -> int:
    started = now_iso()
    svc = svc or service(settings)
    with store.connect() as conn:
        last = store.get_state(conn, NAME, "last_run")
        retry = json.loads(store.get_state(conn, NAME, "retry") or "[]")
    since = (parse_iso(last) - timedelta(days=OVERLAP_DAYS)) if last \
        else datetime.now(timezone.utc) - timedelta(days=settings.gmail_first_run_days)
    query = f"after:{int(since.timestamp())} {settings.gmail_exclude}".strip()

    listed, page = [], None
    while True:
        resp = svc.users().threads().list(userId="me", q=query, maxResults=500, pageToken=page).execute(num_retries=5)
        listed += [(t["id"], t.get("historyId")) for t in resp.get("threads", [])]
        page = resp.get("nextPageToken")
        if not page:
            break
    with store.connect() as conn:
        todo = [tid for tid, hist in listed if store.get_state(conn, NAME, f"thread:{tid}") != hist]
    todo += [tid for tid in retry if tid not in set(todo)]
    log.info("gmail: %d threads since %s, %d new or changed", len(listed), since.date(), len(todo))

    written, failed = 0, []
    for i in range(0, len(todo), BATCH):
        if i:
            time.sleep(PAUSE_S)
        got, batch_failed = _fetch_threads(svc, todo[i:i + BATCH])
        failed += batch_failed
        with store.connect() as conn:
            for tid, th in got.items():
                item = thread_item(th)
                if item:
                    store.put_item(conn, NAME, tid, **item)
                    written += 1
                else:
                    store.delete_item(conn, NAME, tid)
                store.set_state(conn, NAME, f"thread:{tid}", th.get("historyId"))
    # threads moved to trash or spam leave the index (the main listing excludes them, so it never sees them go)
    gone, page = [], None
    while True:
        resp = svc.users().threads().list(userId="me", q=f"after:{int(since.timestamp())} {{in:trash in:spam}}",
                                          includeSpamTrash=True, maxResults=500, pageToken=page).execute(num_retries=5)
        gone += [t["id"] for t in resp.get("threads", [])]
        page = resp.get("nextPageToken")
        if not page:
            break
    with store.connect() as conn:
        for tid in gone:
            store.delete_item(conn, NAME, tid)
        # threads that still failed stay on a retry list, so moving the watermark never drops them
        store.set_state(conn, NAME, "retry", json.dumps(failed))
        store.set_state(conn, NAME, "last_run", started)
    return written
