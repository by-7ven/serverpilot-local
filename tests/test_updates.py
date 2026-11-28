from __future__ import annotations

import pytest

from serverpilot_local.core.updates import check_for_update, parse_manifest, parse_version


def test_parse_version_and_available_update() -> None:
    assert parse_version("1.1.0") == (1, 1, 0)
    result = parse_manifest(
        {
            "version": "1.2.0",
            "url": "https://example.com/ServerPilot-Local.dmg",
            "notes": "Améliorations.",
        },
        "1.1.0",
    )
    assert result.status == "available"
    assert result.latest_version == "1.2.0"


def test_update_manifest_requires_https() -> None:
    with pytest.raises(ValueError):
        parse_manifest(
            {"version": "1.2.0", "url": "http://example.com/app.dmg"},
            "1.1.0",
        )


def test_unconfigured_update_channel_is_explicit(monkeypatch) -> None:
    monkeypatch.delenv("SERVERPILOT_UPDATE_MANIFEST_URL", raising=False)
    result = check_for_update("1.1.0")
    assert result.status == "unconfigured"
