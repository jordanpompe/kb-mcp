from kb_mcp import connectors
from kb_mcp.store import Store, build_match

from .conftest import BASE_URL as BASE

DEMO_FILES = 8


def test_ingest_is_incremental(settings, files_dir):
    store = Store(settings.db_path)
    assert connectors.run(store, settings) == {"files": DEMO_FILES}
    assert connectors.run(store, settings) == {"files": 0}

    (files_dir / "meetings" / "2026-10-06-ops-weekly.md").write_text("# Changed\n\nNew roaster notes.")
    assert connectors.run(store, settings) == {"files": 1}

    (files_dir / "README.md").unlink()
    connectors.run(store, settings)
    assert store.status()["sources"]["files"]["items"] == DEMO_FILES - 1


def test_search_finds_the_decision_with_a_link(store):
    top = store.search("why did we change oat milk supplier")[0]
    assert top["id"] == "files:decisions/2026-09-14-oat-milk-supplier.md"
    assert top["title"].startswith("Decision: switch oat milk supplier")
    assert top["url"].endswith("/decisions/2026-09-14-oat-milk-supplier.md")
    assert top["date"] == "2026-09-14T00:00:00Z"
    assert "«" in top["snippet"]


def test_search_reaches_deep_inside_long_items(store):
    # this sentence is far past the head that the item row keeps
    hits = store.search("exhaust duct insurer policy")
    assert hits[0]["id"] == "files:ops/team-handbook.md"


def test_fetch_rebuilds_long_items_whole(store, files_dir):
    doc = store.fetch("files:ops/team-handbook.md")
    original = (files_dir / "ops" / "team-handbook.md").read_text()
    assert doc["text"] == original.split("---\n", 2)[2].strip()
    assert doc["metadata"]["chars"] > 6000


def test_filters(store):
    assert store.search("roaster", after="2026-11-01T00:00:00Z")
    assert all(h["date"] >= "2026-11-01" for h in store.search("roaster", after="2026-11-01T00:00:00Z"))
    assert store.search("roaster", source="gmail") == []
    recent = store.recent(limit=3)
    assert [r["date"] for r in recent] == sorted((r["date"] for r in recent), reverse=True)


def test_odd_queries_dont_crash(store):
    assert build_match("what is the") == '"what" OR "is" OR "the"'
    assert store.search("") == []
    store.search('quote " AND OR NEAR( *')


def test_secrets_are_masked_on_the_way_in(settings, files_dir):
    (files_dir / "leak.md").write_text("# Setup\n\napi_key=sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123\n")
    store = Store(settings.db_path)
    connectors.run(store, settings)
    text = store.fetch("files:leak.md")["text"]
    assert "sk-ant" not in text and "[MASKED]" in text


def test_unknown_id(store):
    import pytest

    with pytest.raises(KeyError):
        store.fetch("files:nope.md")
    with pytest.raises(KeyError):
        store.fetch("no-colon")


def test_emptied_file_leaves_the_index(store, settings, files_dir):
    (files_dir / "README.md").write_text("")
    connectors.run(store, settings)
    assert "files:README.md" not in [r["id"] for r in store.recent(limit=50)]


def test_new_base_url_refreshes_links(store, settings):
    settings.files_base_url = "https://example.org/notes"
    assert connectors.run(store, settings) == {"files": DEMO_FILES}
    assert store.fetch("files:README.md")["url"] == "https://example.org/notes/README.md"


def test_unknown_source_is_reported_not_raised(store, settings):
    assert connectors.run(store, settings, ["nope"])["nope"].startswith("error: unknown source")


def test_fetch_accepts_links_and_bare_paths(store):
    by_link = store.fetch(f"{BASE}/decisions/2026-09-14-oat-milk-supplier.md?utm_source=chatgpt.com")
    by_path = store.fetch("decisions/2026-09-14-oat-milk-supplier.md")
    assert by_link["id"] == by_path["id"] == "files:decisions/2026-09-14-oat-milk-supplier.md"


def test_the_index_is_private_to_its_owner(tmp_path):
    from kb_mcp.store import Store

    Store(tmp_path / "kb.sqlite")
    assert (tmp_path / "kb.sqlite").stat().st_mode & 0o077 == 0
