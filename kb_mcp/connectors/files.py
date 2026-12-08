"""A local folder of notes and documents (Markdown, text, HTML, CSV, JSON...).

Each file is one item. A Markdown file can start with front matter to set its title, date and link:

    ---
    title: Q3 pricing decision
    date: 2026-09-14
    url: https://docs.example.com/pricing
    ---
"""

import hashlib
import logging
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

from ..config import Settings
from ..store import Store, iso, parse_iso

NAME = "files"
TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".rst", ".org", ".csv", ".tsv", ".json", ".yaml", ".yml",
                   ".html", ".htm", ".eml"}
MAX_BYTES = 5 * 1024 * 1024
FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
HEADING = re.compile(r"^#\s+(.+)$", re.M)

log = logging.getLogger(__name__)


class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> tuple[str, str]:
    parser = _TextOnly()
    parser.feed(raw)
    text = re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts)).strip()
    return parser.title.strip(), text


def parse_front_matter(raw: str) -> tuple[dict[str, str], str]:
    m = FRONT_MATTER.match(raw)
    if not m:
        return {}, raw
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta, raw[m.end():]


def read_file(path: Path, rel: str, settings: Settings) -> dict:
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_front_matter(raw)
    title = meta.get("title", "")
    if path.suffix.lower() in (".html", ".htm"):
        html_title, body = html_to_text(body)
        title = title or html_title
    if not title:
        m = HEADING.search(body)
        title = m.group(1).strip() if m else path.stem.replace("-", " ").replace("_", " ")
    dt = parse_iso(meta["date"]) if meta.get("date") else None
    if dt is None:
        dt = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    url = meta.get("url") or (f"{settings.files_base_url.rstrip('/')}/{quote(rel)}" if settings.files_base_url else "")
    return {"title": title, "ts": iso(dt), "text": body.strip(), "url": url}


def _walk(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if path.is_file() and path.suffix.lower() in TEXT_EXTENSIONS and path.stat().st_size <= MAX_BYTES:
            yield path, rel.as_posix()


def ingest(store: Store, settings: Settings) -> int:
    """Index new and changed files, drop deleted ones. Returns the number of items written."""
    root = settings.files_dir
    if root is None:
        raise RuntimeError("set KB_FILES_DIR to the folder you want to index")
    if not root.is_dir():
        raise RuntimeError(f"KB_FILES_DIR is not a folder: {root}")
    written = 0
    with store.connect() as conn:
        known = store.item_hashes(conn, NAME, key="file_hash")
        seen = set()
        for path, rel in _walk(root):
            seen.add(rel)
            # the link is part of the item: a new KB_FILES_BASE_URL rewrites every file once
            file_hash = hashlib.sha1(path.read_bytes() + (settings.files_base_url or "").encode()).hexdigest()
            if known.get(rel) == file_hash:
                continue
            doc = read_file(path, rel, settings)
            if not doc["text"]:
                store.delete_item(conn, NAME, rel)
                continue
            store.put_item(conn, NAME, rel, ts=doc["ts"], title=doc["title"], text=doc["text"],
                           metadata={"url": doc["url"], "path": rel, "file_hash": file_hash})
            written += 1
        for rel in set(known) - seen:
            store.delete_item(conn, NAME, rel)
            log.info("files: removed %s", rel)
    return written
