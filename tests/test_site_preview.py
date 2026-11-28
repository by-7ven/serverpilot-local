import os
import stat
from pathlib import Path

import pytest

from serverpilot_local.core import site_preview


def test_preview_path_is_stable_and_inside_data_dir(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    first = site_preview.preview_path(tmp_path / "data", project)
    second = site_preview.preview_path(tmp_path / "data", str(project) + "/")
    assert first == second
    assert first.parent == tmp_path / "data" / "previews"
    assert site_preview.existing_preview(tmp_path / "data", project) is None


@pytest.mark.parametrize(
    "url",
    ["https://example.com", "file:///etc/passwd", "http://192.168.1.10:4173", "javascript:alert(1)"],
)
def test_only_local_addresses_are_captured(tmp_path: Path, url: str) -> None:
    with pytest.raises(site_preview.PreviewError):
        site_preview.capture_preview(url, tmp_path / "out.png", browser="/bin/echo")


def test_capture_uses_a_throwaway_profile_and_writes_atomically(tmp_path: Path) -> None:
    fake = tmp_path / "fake-browser"
    log = tmp_path / "arguments.txt"
    fake.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{log}"\n'
        'for arg in "$@"; do case "$arg" in --screenshot=*) '
        'printf "\\211PNG fake" > "${arg#--screenshot=}";; esac; done\n',
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    destination = tmp_path / "data" / "previews" / "site.png"

    result = site_preview.capture_preview(
        "http://127.0.0.1:4173/", destination, browser=str(fake)
    )

    assert result == destination and destination.stat().st_size > 0
    arguments = log.read_text(encoding="utf-8").splitlines()
    assert "--headless=new" in arguments
    profile = next(arg for arg in arguments if arg.startswith("--user-data-dir="))
    assert "serverpilot-preview-" in profile
    assert not Path(profile.split("=", 1)[1]).exists()  # profil supprimé après usage
    assert arguments[-1] == "http://127.0.0.1:4173/"
    assert not list(destination.parent.glob("*.partial.png"))


def test_missing_image_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(site_preview.PreviewError):
        site_preview.capture_preview(
            "http://localhost:4173", tmp_path / "out.png", browser="/usr/bin/true"
        )


def test_preview_is_stale_until_taken_after_start(tmp_path: Path) -> None:
    image = tmp_path / "p.png"
    assert site_preview.preview_is_stale(image, 0)
    image.write_bytes(b"x")
    os.utime(image, (1000, 1000))
    assert site_preview.preview_is_stale(image, 2000)
    assert not site_preview.preview_is_stale(image, 500)
