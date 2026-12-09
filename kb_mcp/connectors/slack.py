"""Slack messages your user token can read. Read-only.

What gets indexed is set by KB_SLACK_SCOPE: "public" (default: public channels the token's user is in),
"private" (plus private channels) or "all" (plus DMs and group DMs: only for a server that you alone
use, since everyone allowed in can search the index). KB_SLACK_CHANNELS narrows it to named channels.
Changing either setting rebuilds the Slack part of the index, so nothing out of scope is left behind.

One item per conversation per day, thread replies inlined under their parent. Needs SLACK_USER_TOKEN
(xoxp-...) from a Slack app with the read scopes listed in the README. First run: the last 180 days
(KB_SLACK_FIRST_RUN_DAYS); later runs re-read the last 2 days so late thread replies are picked up.
"""

import html
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from ..config import Settings
from ..store import Store, iso, now_iso, parse_iso
from ._util import local, trunc

NAME = "slack"
API = "https://slack.com/api/"
SCOPES = {
    "public": "public_channel",
    "private": "public_channel,private_channel",
    "all": "public_channel,private_channel,mpim,im",
}
OVERLAP_DAYS = 2

log = logging.getLogger(__name__)


def _ssl_context():
    """Some Python installs ship without CA certificates: use certifi's bundle when it's there."""
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def api_get(method: str, token: str, **params) -> dict:
    """One Slack Web API GET. Waits and retries on rate limits."""
    url = API + method + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    for attempt in range(6):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After", "5")) + 1)
                continue
            raise
        if not data.get("ok"):
            if data.get("error") == "ratelimited":
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"slack {method}: {data.get('error')}")
        return data
    raise RuntimeError(f"slack {method}: still rate limited after retries")


def pages(get, method: str, token: str, key: str, **params):
    cursor = None
    while True:
        data = get(method, token, limit=200, cursor=cursor, **params)
        yield from data.get(key) or []
        cursor = (data.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


def message_text(msg: dict, names: dict) -> str:
    """Message text with <@U123> mentions and <url|label> links made readable."""
    text = msg.get("text") or ""
    text = re.sub(r"<@([A-Z0-9]+)>", lambda m: "@" + names.get(m.group(1), m.group(1)), text)
    text = re.sub(r"<#[A-Z0-9]+\|([^>]+)>", r"#\1", text)
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2 (\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    files = ", ".join(f.get("name") or f.get("title") or "file" for f in msg.get("files") or [])
    return html.unescape(text) + (f" [files: {files}]" if files else "")


def ingest(store: Store, settings: Settings, get=api_get) -> int:
    token = settings.slack_token
    if not token:
        raise RuntimeError("set SLACK_USER_TOKEN (see README)")
    if settings.slack_scope not in SCOPES:
        raise RuntimeError(f"KB_SLACK_SCOPE must be one of {', '.join(SCOPES)}, not {settings.slack_scope!r}")
    wanted = {c.lower().lstrip("#") for c in settings.slack_channels}
    scope_key = settings.slack_scope + ":" + ",".join(sorted(wanted))
    with store.connect() as conn:
        # before KB_SLACK_SCOPE existed every conversation type was read: treat that as "all"
        if store.get_state(conn, NAME, "scope", "all:" if store.get_state(conn, NAME, "last_run") else scope_key) \
                != scope_key:
            for source_id in store.item_hashes(conn, NAME):
                store.delete_item(conn, NAME, source_id)
            store.set_state(conn, NAME, "last_run", None)
            log.info("slack: scope changed to %s, rebuilding the Slack index", scope_key)
        store.set_state(conn, NAME, "scope", scope_key)
    started = now_iso()
    base = (get("auth.test", token).get("url") or "https://slack.com/").rstrip("/")
    names = {u["id"]: (u.get("profile") or {}).get("real_name") or u.get("name") or u["id"]
             for u in pages(get, "users.list", token, "members")}
    with store.connect() as conn:
        last = store.get_state(conn, NAME, "last_run")
    since = (parse_iso(last) - timedelta(days=OVERLAP_DAYS)) if last \
        else datetime.now(timezone.utc) - timedelta(days=settings.slack_first_run_days)
    # each item is a whole day: start at midnight, or a re-read day would lose its morning messages
    since = since.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    written = 0
    for ch in pages(get, "conversations.list", token, "channels", types=SCOPES[settings.slack_scope],
                    exclude_archived="true"):
        if ch.get("is_channel") and not ch.get("is_member"):
            continue
        cid = ch["id"]
        if wanted and cid.lower() not in wanted and (ch.get("name") or "").lower() not in wanted:
            continue
        label = ("DM with " + names.get(ch.get("user"), "someone")) if ch.get("is_im") else "#" + (ch.get("name") or cid)
        try:
            history = list(pages(get, "conversations.history", token, "messages", channel=cid,
                                 oldest=f"{since.timestamp():.6f}"))
        except RuntimeError as e:  # e.g. the Slackbot DM: listed, but its history isn't readable
            if "channel_not_found" in str(e) or "not_in_channel" in str(e):
                continue
            raise
        days: dict[str, list] = {}
        for m in history:
            if m.get("subtype") in ("channel_join", "channel_leave", "bot_add", "bot_remove"):
                continue
            dt = datetime.fromtimestamp(float(m["ts"]), timezone.utc)
            who = names.get(m.get("user"), m.get("username") or "bot")
            lines = [f"[{local(dt)}] {who}: {message_text(m, names)}"]
            if m.get("reply_count"):
                for r in pages(get, "conversations.replies", token, "messages", channel=cid, ts=m["ts"]):
                    if r["ts"] != m["ts"]:
                        rdt = datetime.fromtimestamp(float(r["ts"]), timezone.utc)
                        lines.append(f"    ↳ [{local(rdt)}] {names.get(r.get('user'), 'bot')}: {message_text(r, names)}")
            days.setdefault(dt.astimezone().date().isoformat(), []).append((dt, m["ts"], who, lines))
        with store.connect() as conn:
            for day, msgs in days.items():
                msgs.sort()
                text = "\n".join(line for *_, lines in msgs for line in lines)
                people = sorted({who for _, _, who, _ in msgs})
                store.put_item(
                    conn, NAME, f"{cid}:{day}", ts=iso(msgs[-1][0]), title=f"Slack {label}, {day}", text=text,
                    head=f"{label}, {day}, {len(msgs)} messages. People: {', '.join(people[:8])}\n{trunc(text, 1500)}",
                    metadata={"url": f"{base}/archives/{cid}/p{msgs[0][1].replace('.', '')}", "channel": label,
                              "messages": len(msgs), "participants": people[:10]},
                )
                written += 1
    with store.connect() as conn:
        store.set_state(conn, NAME, "last_run", started)
    return written
