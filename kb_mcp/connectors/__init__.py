"""Sources. Each module has NAME and ingest(store, settings) -> number of items written."""

import importlib
import logging

from ..config import Settings
from ..store import Store, now_iso

SOURCES = {
    "files": "files",
}

log = logging.getLogger(__name__)


def configured(settings: Settings) -> list[str]:
    """Sources that have what they need to run."""
    names = []
    if settings.files_dir:
        names.append("files")
    return [n for n in names if n in SOURCES]


def run(store: Store, settings: Settings, names: list[str] | None = None) -> dict[str, int | str]:
    """Ingest the given sources (default: every configured one). One failing source doesn't stop the others."""
    results: dict[str, int | str] = {}
    for name in names or configured(settings):
        if name not in SOURCES:
            raise ValueError(f"unknown source {name!r}; known: {', '.join(SOURCES)}")
        module = importlib.import_module(f".{SOURCES[name]}", __name__)
        try:
            results[name] = module.ingest(store, settings)
        except Exception as exc:  # noqa: BLE001 - report and carry on with the next source
            log.exception("ingest failed for %s", name)
            results[name] = f"error: {exc}"
            continue
        with store.connect() as conn:
            store.set_state(conn, "_ingest", name, now_iso())
    return results
