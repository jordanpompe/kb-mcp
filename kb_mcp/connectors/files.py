"""A local folder of notes and documents (Markdown, text, HTML, CSV, JSON, PDF, Word...).

Each file is one item. PDFs and Word files are read as plain text (a scanned PDF with no text
layer has nothing to read and is skipped). A Markdown file can start with front matter to set
its title, date and link:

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
DOCUMENT_EXTENSIONS = {".pdf", ".docx"}
MAX_BYTES = 5 * 1024 * 1024
MAX_DOCX_UNZIPPED_BYTES = 200 * 1024 * 1024
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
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


def pdf_to_text(path: Path) -> tuple[str, str]:
    """(title, text) of a PDF, with a [Page N] line before each page so answers can cite pages."""
    from pypdf import PdfReader

    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("password-protected")
    pages = []
    for n, page in enumerate(reader.pages, 1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception as e:  # one broken page shouldn't lose the rest of the document
            log.warning("files: %s page %d unreadable (%s)", path.name, n, type(e).__name__)
            continue
        if text:
            pages.append(f"[Page {n}]\n{text}")
    title = str((reader.metadata or {}).get("/Title") or "").strip()
    return title, "\n\n".join(pages)


def docx_to_text(path: Path) -> tuple[str, str]:
    """(title, text) of a Word file: paragraphs in order, then each table row as tab-separated cells."""
    import zipfile

    from docx import Document

    with zipfile.ZipFile(path) as zf:   # a small file can unzip to gigabytes: check before parsing
        if sum(i.file_size for i in zf.infolist()) > MAX_DOCX_UNZIPPED_BYTES:
            raise ValueError("unzips to more than 200 MB")
    doc = Document(str(path))
    lines, title = [], (doc.core_properties.title or "").strip()
    for p in doc.paragraphs:
        text = p.text.strip()
        if not text:
            continue
        style = (p.style.name if p.style is not None else "").lower()
        if not title and (style == "title" or style.startswith("heading")):
            title = text
        lines.append(text)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                lines.append("\t".join(cells))
    return title, "\n\n".join(lines)


def read_file(path: Path, rel: str, settings: Settings) -> dict:
    suffix = path.suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS:
        title, body = (pdf_to_text if suffix == ".pdf" else docx_to_text)(path)
        meta = {}
    else:
        raw = path.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_front_matter(raw)
        title = meta.get("title", "")
    if suffix in (".html", ".htm"):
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
    real_root = root.resolve()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        # hidden files, and the ~$name.docx lock files Word leaves while a document is open
        if any(part.startswith(".") for part in rel.parts) or path.name.startswith("~$"):
            continue
        if not path.is_file():
            continue
        if path.is_symlink() and not path.resolve().is_relative_to(real_root):
            continue   # a link to a file outside the folder (another folder, /etc, /proc) stays out
        suffix = path.suffix.lower()
        limit = MAX_BYTES if suffix in TEXT_EXTENSIONS else MAX_DOCUMENT_BYTES if suffix in DOCUMENT_EXTENSIONS else None
        if limit is not None and path.stat().st_size <= limit:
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
            try:
                # the link is part of the item: a new KB_FILES_BASE_URL rewrites every file once
                file_hash = hashlib.sha1(path.read_bytes() + (settings.files_base_url or "").encode()).hexdigest()
                if known.get(rel) == file_hash:
                    continue
                doc = read_file(path, rel, settings)
            except Exception as e:  # damaged, password-protected or unreadable: skip it, don't stop the run
                log.warning("files: skipped %s (%s: %s)", rel, type(e).__name__, e)
                # and drop what was indexed before: a file locked on purpose must stop being searchable
                store.delete_item(conn, NAME, rel)
                continue
            if not doc["text"]:
                if path.suffix.lower() == ".pdf":
                    log.info("files: %s has no text layer (scanned?), skipped", rel)
                store.delete_item(conn, NAME, rel)
                continue
            store.put_item(conn, NAME, rel, ts=doc["ts"], title=doc["title"], text=doc["text"],
                           metadata={"url": doc["url"], "path": rel, "file_hash": file_hash})
            written += 1
        for rel in set(known) - seen:
            store.delete_item(conn, NAME, rel)
            log.info("files: removed %s", rel)
    return written
