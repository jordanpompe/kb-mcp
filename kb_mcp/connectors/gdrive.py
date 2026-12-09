"""Google Drive folders, read-only (drive.readonly scope). One item per file, linked to the file in Drive.

Google Docs and Slides are read as text, Sheets as CSV (Google exports the first sheet only), and PDFs,
Word files and text files the same way as the files source. Subfolders are included; shortcuts and
other file types are skipped. Files that left the folders, or moved to the trash, leave the index on
the next run. Changed files are found by their modified time, so only those are downloaded again.

Two ways to sign in:
- a service account (KB_GDRIVE_SERVICE_ACCOUNT_FILE): share the folders with its email address. Best for
  a team: nothing depends on one person's account.
- your own account: run `kb-mcp gdrive-auth` once (uses the same Google OAuth client file as Gmail).
"""

import logging
import re
import tempfile
from pathlib import Path

from ..config import Settings
from ..store import Store
from . import _google
from .files import DOCUMENT_EXTENSIONS, MAX_BYTES, MAX_DOCUMENT_BYTES, docx_to_text, pdf_to_text

NAME = "gdrive"
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
FOLDER = "application/vnd.google-apps.folder"
EXPORTS = {  # Google's own formats, exported as text
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
}
DOWNLOADS = {  # mime type -> how to read the downloaded bytes
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".rst", ".org"}
FIELDS = "nextPageToken, files(id, name, mimeType, modifiedTime, webViewLink, size, md5Checksum)"

log = logging.getLogger(__name__)


def folder_id(value: str) -> str:
    """A folder id, or a Drive folder link (https://drive.google.com/drive/folders/<id>?usp=...)."""
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", value)
    fid = m.group(1) if m else value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", fid):
        raise RuntimeError(f"not a Drive folder id or link: {value!r}")
    return fid


def service(settings: Settings, interactive: bool = False):
    if settings.gdrive_service_account_file:
        creds = _google.service_account_credentials(settings.gdrive_service_account_file, SCOPES, "Google Drive")
    else:
        creds = _google.user_credentials(settings.gdrive_token_path, SCOPES, settings.google_credentials_path,
                                         interactive=interactive, sign_in_command="kb-mcp gdrive-auth",
                                         what="Google Drive")
    return _google.build("drive", "v3", creds, "Google Drive")


def _list(svc, parent: str):
    token = None
    while True:
        resp = svc.files().list(q=f"'{parent}' in parents and trashed = false", fields=FIELDS, pageSize=1000,
                                pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        yield from resp.get("files", [])
        token = resp.get("nextPageToken")
        if not token:
            return


def walk(svc, roots: list[str]):
    """(file, folder path) for every file under the root folders. Each folder is read once."""
    seen, queue = set(), [(fid, "") for fid in roots]
    while queue:
        parent, path = queue.pop(0)
        if parent in seen:
            continue
        seen.add(parent)
        for f in _list(svc, parent):
            if f["mimeType"] == FOLDER:
                queue.append((f["id"], f"{path}{f['name']}/"))
            elif f["id"] not in seen:          # a file can sit in two of the listed folders
                seen.add(f["id"])
                yield f, path


def _kind(f: dict) -> str | None:
    if f["mimeType"] in EXPORTS:
        return "export"
    if f["mimeType"] in DOWNLOADS:
        return DOWNLOADS[f["mimeType"]]
    suffix = Path(f["name"]).suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS:
        return suffix[1:]
    if suffix in TEXT_SUFFIXES or f["mimeType"].startswith("text/"):
        return "text"
    return None


def read(svc, f: dict, kind: str) -> str:
    if kind == "export":
        data = svc.files().export(fileId=f["id"], mimeType=EXPORTS[f["mimeType"]]).execute()
        return (data.decode("utf-8-sig", errors="replace") if isinstance(data, bytes) else str(data)).strip("\ufeff \t\r\n")
    limit = MAX_BYTES if kind == "text" else MAX_DOCUMENT_BYTES
    if int(f.get("size") or 0) > limit:
        raise ValueError(f"over {limit // (1024 * 1024)} MB")
    data = svc.files().get_media(fileId=f["id"], supportsAllDrives=True).execute()
    if kind == "text":
        return data.decode("utf-8-sig", errors="replace").strip()
    with tempfile.TemporaryDirectory() as tmp:  # the PDF and Word readers take a file
        path = Path(tmp) / f"doc.{kind}"
        path.write_bytes(data)
        return (pdf_to_text if kind == "pdf" else docx_to_text)(path)[1].strip()


def ingest(store: Store, settings: Settings, svc=None) -> int:
    """Index new and changed files, drop the ones that left the folders. Returns the number of items written."""
    roots = [folder_id(v) for v in settings.gdrive_folders]
    if not roots:
        raise RuntimeError("set KB_GDRIVE_FOLDERS to one or more Drive folder ids or links")
    svc = svc or service(settings)
    files = list(walk(svc, roots))       # list before opening the database: no network listing inside the write
    written = 0
    with store.connect() as conn:
        known = store.item_hashes(conn, NAME, key="version")
        seen = set()
        for f, path in files:
            kind = _kind(f)
            if kind is None:
                continue
            seen.add(f["id"])
            version = f"{f.get('modifiedTime')}:{f.get('md5Checksum') or ''}"
            if known.get(f["id"]) == version:
                continue
            try:
                text = read(svc, f, kind)
            except Exception as e:  # too big, damaged, locked, export refused: skip it, don't stop the run
                log.warning("gdrive: skipped %s%s (%s: %s)", path, f["name"], type(e).__name__, e)
                store.delete_item(conn, NAME, f["id"])
                continue
            if not text:
                store.delete_item(conn, NAME, f["id"])
                continue
            store.put_item(conn, NAME, f["id"], ts=f["modifiedTime"], title=f["name"], text=text,
                           metadata={"url": f.get("webViewLink") or f"https://drive.google.com/open?id={f['id']}",
                                     "path": path + f["name"], "version": version})
            written += 1
        for file_id in set(known) - seen:
            store.delete_item(conn, NAME, file_id)
    return written
