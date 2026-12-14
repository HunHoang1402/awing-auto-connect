import pytest


@pytest.fixture(autouse=True)
def _isolated_app_dir(tmp_path, monkeypatch):
    """Keep every test's config/log out of the real %LOCALAPPDATA%\\AWINGAutoConnect."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
