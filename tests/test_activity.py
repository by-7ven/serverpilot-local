from __future__ import annotations

import json
from pathlib import Path

import pytest

from serverpilot_local.core.activity import ActivityJournal


def test_activity_is_newest_first_bounded_and_persistent(tmp_path: Path) -> None:
    journal = ActivityJournal(tmp_path / "data", max_events=3)

    for index in range(5):
        journal.record(
            "site_started",
            f"Projet {index}",
            f"Lancement {index}",
            "success",
            occurred_at=f"2026-07-29T10:0{index}:00+00:00",
        )

    assert [event["project"] for event in journal.events] == [
        "Projet 4",
        "Projet 3",
        "Projet 2",
    ]
    assert ActivityJournal(tmp_path / "data", max_events=3).recent(2) == journal.events[:2]
    assert len(json.loads(journal.path.read_text(encoding="utf-8"))) == 3


def test_activity_keeps_only_public_fields_and_redacts_sensitive_values(
    tmp_path: Path,
) -> None:
    journal = ActivityJournal(tmp_path / "activity.json")

    event = journal.record(
        "Launch completed / token=event-secret",
        "/Users/alex/Sites/cabinet",
        (
            "PID: 4821 token=abc123 password:super-secret "
            "Authorization: Bearer authorization-secret "
            'api_key="quoted secret value" '
            "client_secret client-value session_token=session-value "
            "https://alex:motdepasse@example.test/espace "
            "private_key SUPERSECRET SECOND-BLOCK THIRD-BLOCK "
        ),
        "success",
        occurred_at="2026-07-29T12:30:00+02:00",
    )

    assert set(event) == {"type", "project", "summary", "timestamp", "result"}
    assert event["project"] == "cabinet"
    assert event["timestamp"] == "2026-07-29T10:30:00+00:00"
    serialized = journal.path.read_text(encoding="utf-8")
    for sensitive in (
        "4821",
        "abc123",
        "super-secret",
        "Bearer-private",
        "authorization-secret",
        "quoted secret value",
        "client-value",
        "session-value",
        "SUPERSECRET",
        "SECOND-BLOCK",
        "THIRD-BLOCK",
        "motdepasse",
        "event-secret",
    ):
        assert sensitive not in serialized
    assert "example.test/espace" in serialized


def test_invalid_existing_activity_is_ignored_and_replaced_atomically(
    tmp_path: Path,
) -> None:
    path = tmp_path / "activity.json"
    path.write_text("{broken", encoding="utf-8")
    journal = ActivityJournal(path)

    journal.append("analysis_failed", "Portfolio", "Analyse interrompue", "failure")

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload[0]["type"] == "analysis_failed"
    assert payload[0]["result"] == "failure"


def test_failed_atomic_replace_preserves_the_previous_activity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal = ActivityJournal(tmp_path / "activity.json")
    journal.record("site_started", "Portfolio", "Site lancé", "success")
    previous = journal.path.read_bytes()

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("serverpilot_local.core.activity.os.replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        journal.record("site_stopped", "Portfolio", "Site arrêté", "success")

    assert journal.path.read_bytes() == previous
    assert list(tmp_path.glob(".activity.json.*.tmp")) == []
