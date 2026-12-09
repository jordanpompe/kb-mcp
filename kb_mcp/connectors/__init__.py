"""Sources. Each module has NAME and ingest(store, settings) -> number of items written."""

import importlib
import logging

from ..config import Settings
from ..store import Store, now_iso

SOURCES = {
    "files": "files",
    "gmail": "gmail",
    "gdrive": "gdrive",
    "slack": "slack",
    "claude-code": "claude_code",
}

log = logging.getLogger(__name__)


def configured(settings: Settings) -> list[str]:
    """Sources that have what they need to run."""
    names = []
    if settings.files_dir:
        names.append("files")
    if settings.gmail_token_path.exists():
        names.append("gmail")
    if settings.gdrive_folders and (settings.gdrive_service_account_file or settings.gdrive_token_path.exists()):
        names.append("gdrive")
    if settings.slack_token:
        names.append("slack")
    if settings.claude_code_enabled:
        names.append("claude-code")
    return names


def run(store: Store, settings: Settings, names: list[str] | None = None) -> dict[str, int | str]:
    """Ingest the given sources (default: every configured one). One failing source doesn't stop the others."""
    results: dict[str, int | str] = {}
    for name in names or configured(settings):
        if name not in SOURCES:
            results[name] = f"error: unknown source; known: {', '.join(SOURCES)}"
            continue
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
