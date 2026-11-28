import pytest

from serverpilot_local.core import site_preview


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch):
    """Les tests ne lancent jamais le vrai Chrome pour capturer des aperçus."""
    monkeypatch.setattr(site_preview, "find_browser", lambda: None)
