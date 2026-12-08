import shutil
from pathlib import Path

import pytest

from kb_mcp import connectors
from kb_mcp.config import Settings
from kb_mcp.store import Store

DEMO = Path(__file__).resolve().parent.parent / "demo-data"
BASE_URL = "https://github.com/example/kb-mcp/blob/main/demo-data"


@pytest.fixture
def files_dir(tmp_path):
    """A private copy of the demo data, so tests can change files."""
    target = tmp_path / "notes"
    shutil.copytree(DEMO, target)
    return target


@pytest.fixture
def settings(tmp_path, files_dir):
    return Settings(data_dir=tmp_path / "data", files_dir=files_dir, files_base_url=BASE_URL)


@pytest.fixture
def store(settings):
    s = Store(settings.db_path)
    connectors.run(s, settings)
    return s
