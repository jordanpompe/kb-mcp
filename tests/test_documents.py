"""PDF and Word files in the files source."""

import logging

import pytest

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kb_mcp.connectors import files
from kb_mcp.store import Store


def write_pdf(path, pages: list[str], title: str | None = None, password: str | None = None):
    """A real PDF with a text layer: one line of Helvetica text per page (empty string = no text)."""
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
        })
        stream = DecodedStreamObject()
        if text:
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    if title:
        writer.add_metadata({"/Title": title})
    if password:
        writer.encrypt(password)
    with open(path, "wb") as fh:
        writer.write(fh)


def write_docx(path, heading: str, paragraphs: list[str], table: list[list[str]] | None = None):
    doc = Document()
    doc.add_heading(heading, level=1)
    for p in paragraphs:
        doc.add_paragraph(p)
    if table:
        t = doc.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                t.cell(r, c).text = value
    doc.save(path)


def test_pdf_text_with_page_markers_and_title(tmp_path, settings):
    pdf = settings.files_dir / "policies" / "refunds.pdf"
    pdf.parent.mkdir()
    write_pdf(pdf, ["Refunds are paid within 14 days.", "Gift cards are never refunded."], title="Refund policy")
    store = Store(settings.db_path)
    files.ingest(store, settings)

    doc = store.fetch("files:policies/refunds.pdf")
    assert doc["title"] == "Refund policy"
    assert "[Page 1]\nRefunds are paid within 14 days." in doc["text"]
    assert "[Page 2]\nGift cards are never refunded." in doc["text"]
    assert doc["url"].endswith("/policies/refunds.pdf")
    assert store.search("gift cards refunded")[0]["id"] == "files:policies/refunds.pdf"


def test_word_paragraphs_and_tables(settings):
    write_docx(settings.files_dir / "onboarding.docx", "Client onboarding",
               ["Send the welcome pack on day one."], table=[["Step", "Owner"], ["Kick-off call", "Priya"]])
    store = Store(settings.db_path)
    files.ingest(store, settings)

    doc = store.fetch("files:onboarding.docx")
    assert doc["title"] == "Client onboarding"
    assert "Send the welcome pack on day one." in doc["text"]
    assert "Kick-off call\tPriya" in doc["text"]
    assert store.search("kick-off call owner")[0]["id"] == "files:onboarding.docx"


def test_unreadable_documents_are_skipped_not_fatal(settings, caplog):
    write_pdf(settings.files_dir / "scan.pdf", [""])                                # no text layer
    write_pdf(settings.files_dir / "locked.pdf", ["Salaries 2027"], password="s3cret")
    (settings.files_dir / "broken.docx").write_bytes(b"not a zip")
    (settings.files_dir / "broken.pdf").write_bytes(b"%PDF-1.7 garbage")
    store = Store(settings.db_path)

    with caplog.at_level(logging.INFO, logger=files.__name__):
        written = files.ingest(store, settings)

    assert written > 0                                                               # the demo notes still went in
    for name in ("scan.pdf", "locked.pdf", "broken.docx", "broken.pdf"):
        with pytest.raises(KeyError):
            store.fetch(f"files:{name}")
    assert "Salaries" not in str(store.search("salaries"))
    assert "scan.pdf has no text layer" in caplog.text
    assert "skipped locked.pdf" in caplog.text and "skipped broken.docx" in caplog.text


def test_links_out_of_the_folder_and_word_zip_bombs_stay_out(settings, tmp_path, monkeypatch, caplog):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secrets.md").write_text("# Payroll\n\nmarmalade payroll figures")
    (settings.files_dir / "link.md").symlink_to(outside / "secrets.md")
    (settings.files_dir / "handbook-link.md").symlink_to(settings.files_dir / "ops" / "team-handbook.md")
    write_docx(settings.files_dir / "big.docx", "Big", ["tangerine " * 2000])
    monkeypatch.setattr(files, "MAX_DOCX_UNZIPPED_BYTES", 5000)
    store = Store(settings.db_path)
    with caplog.at_level(logging.INFO, logger=files.__name__):
        files.ingest(store, settings)
    assert not store.search("marmalade payroll")
    assert store.fetch("files:handbook-link.md")                  # a link inside the folder is fine
    with pytest.raises(KeyError):
        store.fetch("files:big.docx")
    assert "skipped big.docx" in caplog.text


def test_a_document_locked_later_stops_being_searchable(settings):
    pdf = settings.files_dir / "salaries.pdf"
    write_pdf(pdf, ["Salaries 2027"])
    store = Store(settings.db_path)
    files.ingest(store, settings)
    assert store.search("salaries")
    write_pdf(pdf, ["Salaries 2027"], password="s3cret")      # someone restricts it
    files.ingest(store, settings)
    with pytest.raises(KeyError):
        store.fetch("files:salaries.pdf")
    assert "Salaries" not in str(store.search("salaries"))


def test_word_lock_files_and_unknown_types_are_ignored(settings, caplog):
    (settings.files_dir / "~$boarding.docx").write_bytes(b"lock")
    (settings.files_dir / "empty.bin").write_bytes(b"")
    with caplog.at_level(logging.INFO, logger=files.__name__):
        files.ingest(Store(settings.db_path), settings)
    assert "boarding" not in caplog.text and "empty.bin" not in caplog.text
    assert not [rel for _, rel in files._walk(settings.files_dir) if rel in ("~$boarding.docx", "empty.bin")]
