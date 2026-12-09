"""Google Drive source, against a fake Drive API (same call shapes as googleapiclient)."""

import io
import logging

import pytest

from kb_mcp import connectors
from kb_mcp.config import Settings
from kb_mcp.connectors import gdrive
from kb_mcp.store import Store
from tests.test_documents import write_docx, write_pdf

DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
FOLDER = "application/vnd.google-apps.folder"


class Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeDrive:
    """files: id -> dict(name, mimeType, parents, modifiedTime, content bytes, trashed)."""

    def __init__(self, files):
        self.store, self.downloads = files, []

    def files(self):
        return self

    def list(self, q, fields, pageSize, pageToken, supportsAllDrives, includeItemsFromAllDrives):
        parent = q.split("'")[1]
        rows = [{"id": fid, "webViewLink": f"https://docs.google.com/d/{fid}", "size": str(len(f.get("content", b""))),
                 **{k: v for k, v in f.items() if k not in ("parents", "content", "trashed")}}
                for fid, f in self.store.items() if parent in f["parents"] and not f.get("trashed")]
        # two pages, like a big folder
        page = 0 if pageToken is None else 1
        half = rows[: len(rows) // 2 or 1] if page == 0 else rows[len(rows) // 2 or 1:]
        return Call(lambda: {"files": half, **({"nextPageToken": "p2"} if page == 0 and len(rows) > 1 else {})})

    def export(self, fileId, mimeType):
        self.downloads.append(fileId)
        return Call(lambda: self.store[fileId]["content"])

    def get_media(self, fileId, supportsAllDrives):
        self.downloads.append(fileId)
        return Call(lambda: self.store[fileId]["content"])


def file_bytes(writer, *args):
    buf = io.BytesIO()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "f"
        writer(path, *args)
        buf.write(path.read_bytes())
    return buf.getvalue()


@pytest.fixture
def drive():
    return FakeDrive({
        "sub": {"name": "Policies", "mimeType": FOLDER, "parents": ["ROOT"], "modifiedTime": "2026-11-01T10:00:00Z"},
        "d1": {"name": "Refund policy", "mimeType": DOC, "parents": ["ROOT"], "modifiedTime": "2026-11-02T10:00:00Z",
               "content": "\ufeffRefunds are paid within 14 days of the request.".encode()},
        "s1": {"name": "Price list", "mimeType": SHEET, "parents": ["sub"], "modifiedTime": "2026-11-03T10:00:00Z",
               "content": b"Item,Price\nFlat white,3.40\n"},
        "p1": {"name": "Supplier contract.pdf", "mimeType": "application/pdf", "parents": ["sub"],
               "modifiedTime": "2026-11-04T10:00:00Z",
               "content": file_bytes(write_pdf, ["Delivery every Tuesday before 7am."])},
        "w1": {"name": "Onboarding.docx", "parents": ["ROOT"], "modifiedTime": "2026-11-05T10:00:00Z",
               "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "content": file_bytes(write_docx, "Onboarding", ["Badge pickup at the front desk."])},
        "img": {"name": "logo.png", "mimeType": "image/png", "parents": ["ROOT"], "modifiedTime": "2026-11-05T10:00:00Z",
                "content": b"\x89PNG"},
        "old": {"name": "Old memo", "mimeType": DOC, "parents": ["ROOT"], "modifiedTime": "2026-01-01T10:00:00Z",
                "content": b"Old memo text", "trashed": True},
    })


def settings_for(tmp_path, **kw):
    return Settings(data_dir=tmp_path, gdrive_folders=["https://drive.google.com/drive/folders/ROOT?usp=sharing"], **kw)


def test_drive_folders_become_linked_items(tmp_path, drive):
    store = Store(tmp_path / "kb.sqlite")
    assert gdrive.ingest(store, settings_for(tmp_path), svc=drive) == 4

    hit = store.search("refunds paid")[0]
    assert hit["id"] == "gdrive:d1" and hit["title"] == "Refund policy"
    assert hit["url"] == "https://docs.google.com/d/d1"
    assert store.fetch("gdrive:d1")["text"].startswith("Refunds")   # Google's byte order mark is dropped
    assert "Flat white,3.40" in store.fetch("gdrive:s1")["text"]
    assert "[Page 1]\nDelivery every Tuesday" in store.fetch("gdrive:p1")["text"]
    assert "Badge pickup" in store.fetch("gdrive:w1")["text"]
    for skipped in ("img", "old", "sub"):          # images, the trash and folders aren't items
        with pytest.raises(KeyError):
            store.fetch(f"gdrive:{skipped}")


def test_unchanged_files_are_not_downloaded_again(tmp_path, drive):
    store = Store(tmp_path / "kb.sqlite")
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)
    drive.downloads.clear()
    drive.store["d1"].update(modifiedTime="2026-12-01T10:00:00Z", content=b"Refunds are paid within 30 days.")
    assert gdrive.ingest(store, settings_for(tmp_path), svc=drive) == 1
    assert drive.downloads == ["d1"]
    assert "30 days" in store.fetch("gdrive:d1")["text"]


def test_trashed_and_moved_out_files_leave_the_index(tmp_path, drive):
    store = Store(tmp_path / "kb.sqlite")
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)
    drive.store["d1"]["trashed"] = True
    drive.store["p1"]["parents"] = ["ELSEWHERE"]
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)
    for gone in ("d1", "p1"):
        with pytest.raises(KeyError):
            store.fetch(f"gdrive:{gone}")
    assert store.fetch("gdrive:s1")


def test_a_file_that_fails_is_skipped_and_dropped(tmp_path, drive, caplog):
    store = Store(tmp_path / "kb.sqlite")
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)
    drive.store["p1"].update(modifiedTime="2026-12-01T10:00:00Z", content=b"%PDF-1.7 broken")
    with caplog.at_level(logging.WARNING, logger=gdrive.__name__):
        gdrive.ingest(store, settings_for(tmp_path), svc=drive)
    assert "skipped Policies/Supplier contract.pdf" in caplog.text
    with pytest.raises(KeyError):
        store.fetch("gdrive:p1")
    assert store.fetch("gdrive:d1")


def test_a_listing_error_deletes_nothing(tmp_path, drive):
    store = Store(tmp_path / "kb.sqlite")
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)

    class Down(FakeDrive):
        def list(self, *a, **k):
            raise RuntimeError("503 backend error")

    with pytest.raises(RuntimeError):
        gdrive.ingest(store, settings_for(tmp_path), svc=Down(drive.store))
    assert store.fetch("gdrive:d1")


def test_folder_values(tmp_path):
    assert gdrive.folder_id("https://drive.google.com/drive/u/0/folders/1AbC-_9?usp=sharing") == "1AbC-_9"
    assert gdrive.folder_id(" 1AbC ") == "1AbC"
    with pytest.raises(RuntimeError):
        gdrive.folder_id("x' or name contains '")


def test_drive_is_configured_only_with_a_way_to_sign_in(tmp_path):
    assert "gdrive" not in connectors.configured(settings_for(tmp_path))
    key = tmp_path / "sa.json"
    key.write_text("{}")
    assert "gdrive" in connectors.configured(settings_for(tmp_path, gdrive_service_account_file=key))
    s = Settings.load(env={"KB_GDRIVE_FOLDERS": "A, https://drive.google.com/drive/folders/B",
                           "KB_GDRIVE_SERVICE_ACCOUNT_FILE": str(key)}, dotenv=tmp_path / "none")
    assert s.gdrive_folders == ["A", "https://drive.google.com/drive/folders/B"]
    assert s.gdrive_service_account_file == key


def test_a_subfolder_listing_error_deletes_nothing(tmp_path, drive):
    store = Store(tmp_path / "kb.sqlite")
    gdrive.ingest(store, settings_for(tmp_path), svc=drive)

    class SubDown(FakeDrive):
        def list(self, q, *a, **k):
            if "'sub'" in q:
                raise RuntimeError("503 backend error")
            return super().list(q, *a, **k)

    with pytest.raises(RuntimeError):
        gdrive.ingest(store, settings_for(tmp_path), svc=SubDown(drive.store))
    for kept in ("d1", "s1", "p1", "w1"):
        assert store.fetch(f"gdrive:{kept}")
