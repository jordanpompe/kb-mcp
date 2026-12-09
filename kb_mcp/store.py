"""SQLite store with full-text search.

One "item" is one thing you'd want cited: a file, an email thread, a Slack channel-day, a Claude Code
session. Every item has one item row. Long items also get "raw" chunk rows, so a match deep inside a
long text still finds the item. Search ranks item rows and chunk rows separately, plus the items that
contain every word of the query, then fuses the three lists (reciprocal rank fusion) with a small bonus
for recent items.
"""

import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .safety import mask_secrets

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,   -- item | raw
    source        TEXT NOT NULL,   -- files | gmail | slack | claude-code
    source_id     TEXT NOT NULL,   -- id of the item in its source (path, thread id, session id)
    ts            TEXT NOT NULL,   -- ISO 8601, UTC
    title         TEXT,
    content       TEXT,
    metadata      TEXT             -- JSON: url, path, hash, long, part...
);
CREATE INDEX IF NOT EXISTS docs_item ON docs(source, source_id);
CREATE INDEX IF NOT EXISTS docs_ts ON docs(ts);

CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    title, content,
    content='docs', content_rowid='id',
    tokenize='porter unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
    INSERT INTO docs_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
END;
CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
    INSERT INTO docs_fts(docs_fts, rowid, title, content) VALUES ('delete', old.id, old.title, old.content);
END;
CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
    INSERT INTO docs_fts(docs_fts, rowid, title, content) VALUES ('delete', old.id, old.title, old.content);
    INSERT INTO docs_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
END;

CREATE TABLE IF NOT EXISTS ingest_state (
    source    TEXT NOT NULL,
    key       TEXT NOT NULL,
    watermark TEXT,
    PRIMARY KEY (source, key)
);
"""

LONG_CHARS = 6000     # longer items get chunk rows; their item row keeps only the head
HEAD_CHARS = 1500
RAW_CHUNK = 4000

RRF_K = 20            # low k keeps the gap between rank 1 and rank 3 meaningful in small folders
RAW_WEIGHT = 0.5
ALL_WORDS_WEIGHT = 1.0  # items holding every query word: in small folders common words score ~0 in bm25
RECENCY_DAYS = 180
RECENCY_WEIGHT = 0.2  # a brand-new item gets a fifth of a rank-1 hit as bonus: tips near-ties toward newer items
CANDIDATES = 300      # rows pulled from each FTS list before fusion

STOPWORDS = set("""
a an and are as at be by did do does for from had has have how i in is it its me my of on or our
so that the their this to was we were what when where which who why will with you your
le la les un une des du de et ou est sur dans pour par avec que qui quoi ce cette mes mon ma
""".split())


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts: str | None) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def chunk_text(text: str, size: int = RAW_CHUNK) -> list[str]:
    """Split into <= size chunks, preferring line breaks. Joining the chunks gives the text back."""
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            nl = text.rfind("\n", start + size // 2, end)
            if nl > start:
                end = nl + 1
        chunks.append(text[start:end])
        start = end
    return chunks


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def build_match(query: str, op: str = "OR") -> str:
    """Free text -> quoted words joined by OR (or AND) for FTS5 (stopwords dropped unless that leaves nothing)."""
    words = [w.strip(".,;:!?()[]{}'\"`") for w in query.split()]
    words = [w for w in words if w]
    kept = [w for w in words if w.lower() not in STOPWORDS] or words
    seen, terms = set(), []
    for w in kept:
        if w.lower() in seen:
            continue
        seen.add(w.lower())
        terms.append('"' + w.replace('"', '""') + '"')
    return f" {op} ".join(terms)


def make_id(source: str, source_id: str) -> str:
    return f"{source}:{source_id}"


def split_id(doc_id: str) -> tuple[str, str]:
    source, sep, source_id = doc_id.partition(":")
    if not sep or not source or not source_id:
        raise KeyError(f"not a document id: {doc_id!r} (expected 'source:id')")
    return source, source_id


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)   # the index holds mail and documents: owner only
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A short-lived connection: commits on success, rolls back on error, always closes."""
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------ writing

    @staticmethod
    def put_item(conn: sqlite3.Connection, source: str, source_id: str, *, ts: str, title: str,
                 text: str, metadata: dict | None = None, head: str | None = None) -> None:
        """Replace an item: its old rows go, the new item row (+ chunks when long) come in.
        head: what the item row of a long item holds (default: the start of the text).
        Secrets are masked here, the only write path into the index."""
        title = mask_secrets(title or source_id)
        text = mask_secrets(text or "")
        long_item = len(text) > LONG_CHARS
        meta = dict(metadata or {}, long=int(long_item), chars=len(text), hash=text_hash(text))
        head = mask_secrets(head)[:HEAD_CHARS * 2] if head else text[:HEAD_CHARS]
        rows = [("item", ts, title, head if long_item else text, meta)]
        if long_item:
            parts = chunk_text(text)
            for i, part in enumerate(parts, 1):
                rows.append(("raw", ts, f"{title} (part {i}/{len(parts)})", part, {"part": i}))
        conn.execute("DELETE FROM docs WHERE source=? AND source_id=?", (source, source_id))
        conn.executemany(
            "INSERT INTO docs(kind, source, source_id, ts, title, content, metadata) VALUES (?,?,?,?,?,?,?)",
            [(kind, source, source_id, ts_, t, c, json.dumps(m, ensure_ascii=False))
             for kind, ts_, t, c, m in rows],
        )

    @staticmethod
    def delete_item(conn: sqlite3.Connection, source: str, source_id: str) -> None:
        conn.execute("DELETE FROM docs WHERE source=? AND source_id=?", (source, source_id))

    @staticmethod
    def item_hashes(conn: sqlite3.Connection, source: str, key: str = "hash") -> dict[str, str]:
        """source_id -> metadata[key] for every item of a source (to skip unchanged items)."""
        rows = conn.execute(
            "SELECT source_id, json_extract(metadata, '$.' || ?) AS h FROM docs WHERE source=? AND kind='item'",
            (key, source),
        )
        return {r["source_id"]: r["h"] for r in rows}

    @staticmethod
    def get_state(conn: sqlite3.Connection, source: str, key: str, default: str | None = None) -> str | None:
        row = conn.execute("SELECT watermark FROM ingest_state WHERE source=? AND key=?", (source, key)).fetchone()
        return row["watermark"] if row else default

    @staticmethod
    def set_state(conn: sqlite3.Connection, source: str, key: str, value: str | None) -> None:
        conn.execute(
            "INSERT INTO ingest_state(source, key, watermark) VALUES (?,?,?) "
            "ON CONFLICT(source, key) DO UPDATE SET watermark=excluded.watermark",
            (source, key, value),
        )

    # ------------------------------------------------------------ reading

    def search(self, query: str, *, source: str | None = None, after: str | None = None,
               limit: int = 10) -> list[dict]:
        match = build_match(query)
        if not match:
            return []
        with self.connect() as conn:
            conn.execute("BEGIN")  # one snapshot even if an ingest writes meanwhile
            items = _collapse(_ranked(conn, match, False, after, source))
            raw = _collapse(_ranked(conn, match, True, after, source))
            match_all = build_match(query, "AND")
            all_words = _collapse(_ranked(conn, match_all, None, after, source)) if match_all != match else {}

            now = datetime.now(timezone.utc)
            scored = []
            for key in set(items) | set(raw):
                score = 0.0
                if key in items:
                    score += 1.0 / (RRF_K + items[key][0])
                if key in raw:
                    score += RAW_WEIGHT / (RRF_K + raw[key][0])
                if key in all_words:
                    score += ALL_WORDS_WEIGHT / (RRF_K + all_words[key][0])
                best = (items.get(key) or raw.get(key))[1]
                dt = parse_iso(best["ts"])
                age = max((now - dt).total_seconds() / 86400, 0) if dt else 3650
                score += RECENCY_WEIGHT * math.exp(-age / RECENCY_DAYS) / (RRF_K + 1)
                scored.append((score, key, best))
            scored.sort(key=lambda s: s[0], reverse=True)

            results = []
            for score, (source_name, source_id), best in scored[:limit]:
                item = _item_row(conn, source_name, source_id)
                if item is None:
                    continue
                results.append(_summary(item, snippet=best["snip"], score=score))
            return results

    def recent(self, *, source: str | None = None, after: str | None = None, limit: int = 20) -> list[dict]:
        where, args = ["kind='item'"], []
        if source:
            where.append("source=?")
            args.append(source)
        if after:
            where.append("ts>=?")
            args.append(after)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM docs WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?", (*args, limit)
            ).fetchall()
            return [_summary(r, snippet=_oneline(r["content"])) for r in rows]

    def fetch(self, doc_id: str) -> dict:
        """The full text of one item, rebuilt from its chunks when it is long.
        doc_id is the id search returned; its link or bare path work too (assistants sometimes pass those)."""
        with self.connect() as conn:
            conn.execute("BEGIN")  # item row and chunks from the same snapshot
            item = _resolve(conn, doc_id.strip())
            if item is None:
                raise KeyError(f"no document with id {doc_id!r}: pass an id exactly as search returned it")
            source, source_id = item["source"], item["source_id"]
            meta = json.loads(item["metadata"] or "{}")
            text = item["content"] or ""
            if meta.get("long"):
                parts = conn.execute(
                    "SELECT content FROM docs WHERE source=? AND source_id=? AND kind='raw' "
                    "ORDER BY CAST(json_extract(metadata, '$.part') AS INTEGER)",
                    (source, source_id),
                ).fetchall()
                text = "".join(p["content"] for p in parts) or text
            out = _summary(item)
            out["text"] = text
            out["metadata"] = {k: v for k, v in meta.items() if k not in ("hash", "long")}
            return out

    def status(self) -> dict:
        with self.connect() as conn:
            by_source = {
                r["source"]: {"items": r["n"], "newest": r["newest"]}
                for r in conn.execute(
                    "SELECT source, COUNT(*) AS n, MAX(ts) AS newest FROM docs WHERE kind='item' GROUP BY source"
                )
            }
            for r in conn.execute("SELECT key, watermark FROM ingest_state WHERE source='_ingest'"):
                by_source.setdefault(r["key"], {"items": 0, "newest": None})["last_ingest"] = r["watermark"]
            return {"sources": by_source, "items": sum(s["items"] for s in by_source.values())}


def _ranked(conn, match, raw, after, source):
    # Raw side: chunk rows, plus short items (their item row is their full text, they have no chunks).
    """raw=False: item rows. raw=True: the full text (chunks, and short items). raw=None: every row."""
    raw_filter = "(d.kind = 'raw' OR (d.kind = 'item' AND json_extract(d.metadata, '$.long') = 0))"
    where = ["docs_fts MATCH ?"]
    if raw is not None:
        where.append(raw_filter if raw else "d.kind = 'item'")
    args = [match]
    if after:
        where.append("d.ts >= ?")
        args.append(after)
    if source:
        where.append("d.source = ?")
        args.append(source)
    sql = f"""
        SELECT d.id, d.kind, d.source, d.source_id, d.ts, d.title,
               snippet(docs_fts, 1, '«', '»', '…', 24) AS snip,
               bm25(docs_fts, 3.0, 1.0) AS score
        FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
        WHERE {' AND '.join(where)}
        ORDER BY score LIMIT {CANDIDATES}
    """
    return conn.execute(sql, args).fetchall()


def _collapse(rows):
    """Rank rows -> rank items: an item's rank is the rank of its best row."""
    items = {}
    for row in rows:
        key = (row["source"], row["source_id"])
        if key not in items:
            items[key] = (len(items) + 1, row)
    return items


def _item_row(conn, source, source_id):
    return conn.execute(
        "SELECT * FROM docs WHERE source=? AND source_id=? AND kind='item' LIMIT 1", (source, source_id)
    ).fetchone()


def _resolve(conn, ref: str):
    """id "source:source_id", else the item's link (tracking query dropped), else a unique bare source_id."""
    if ":" in ref and not ref.startswith(("http://", "https://")):
        source, _, source_id = ref.partition(":")
        row = _item_row(conn, source, source_id)
        if row is not None:
            return row
    if ref.startswith(("http://", "https://")):
        url = ref.split("?utm_", 1)[0].split("&utm_", 1)[0]
        rows = conn.execute(
            "SELECT * FROM docs WHERE kind='item' AND json_extract(metadata, '$.url') = ? LIMIT 2", (url,)
        ).fetchall()
        return rows[0] if len(rows) == 1 else None
    rows = conn.execute("SELECT * FROM docs WHERE kind='item' AND source_id = ? LIMIT 2", (ref,)).fetchall()
    return rows[0] if len(rows) == 1 else None


def _oneline(text: str | None, width: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _summary(row, snippet: str | None = None, score: float | None = None) -> dict:
    meta = json.loads(row["metadata"] or "{}")
    out = {
        "id": make_id(row["source"], row["source_id"]),
        "title": row["title"],
        "url": meta.get("url") or "",
        "source": row["source"],
        "date": row["ts"],
    }
    if snippet is not None:
        out["snippet"] = _oneline(snippet, 400)
    if score is not None:
        out["score"] = round(score, 5)
    return out
