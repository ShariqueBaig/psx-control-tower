import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Every test gets its own empty SQLite DB and mock LLM mode."""
    monkeypatch.setenv("CTOWER_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("CTOWER_LLM_MODE", "mock")
    from ctower.core import db
    db.init_db()
    yield
