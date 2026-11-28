from types import SimpleNamespace

import pytest

import serverpilot_local.core.networking as module
from serverpilot_local.core.networking import (
    discover_lan_ipv4,
    is_lan_ipv4,
    lan_url,
    localhost_url,
    slugify_localhost_alias,
    unique_localhost_slug,
)


def test_slugify_localhost_alias_normalizes_a_dns_label() -> None:
    assert slugify_localhost_alias("  Cabinet Martin & Associes  ") == (
        "cabinet-martin-associes"
    )
    assert slugify_localhost_alias("***") == "projet"
    assert len(slugify_localhost_alias("a" * 100)) == 63


def test_unique_slug_uses_a_stable_suffix_only_on_collision() -> None:
    assert unique_localhost_slug("Portfolio", identity="/a/portfolio") == "portfolio"

    first = unique_localhost_slug(
        "Portfolio",
        identity="/a/portfolio",
        occupied={"portfolio"},
    )
    second = unique_localhost_slug(
        "Portfolio",
        identity="/a/portfolio",
        occupied={"portfolio"},
    )

    assert first == second
    assert first.startswith("portfolio-")
    assert len(first) <= 63


def test_localhost_url_keeps_an_explicit_port() -> None:
    assert localhost_url("Mon Projet", 4174) == "http://mon-projet.localhost:4174"
    with pytest.raises(ValueError, match="port"):
        localhost_url("projet", 70_000)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("172.31.255.254", True),
        ("192.168.1.20", True),
        ("127.0.0.1", False),
        ("169.254.1.2", False),
        ("172.32.0.1", False),
        ("8.8.8.8", False),
        ("::1", False),
        ("not-an-address", False),
    ],
)
def test_is_lan_ipv4_accepts_only_rfc1918_unicast(address: str, expected: bool) -> None:
    assert is_lan_ipv4(address) is expected


def test_discover_lan_ipv4_can_use_safe_explicit_candidates() -> None:
    assert discover_lan_ipv4(["127.0.0.1", "8.8.8.8", "192.168.0.42"]) == (
        "192.168.0.42"
    )
    assert discover_lan_ipv4(["127.0.0.1", "169.254.4.5"]) is None


def test_lan_url_rejects_addresses_that_must_not_be_exposed() -> None:
    assert lan_url("192.168.1.12", 4174) == "http://192.168.1.12:4174"
    with pytest.raises(ValueError, match="IPv4 privée"):
        lan_url("203.0.113.10", 4174)


def test_macos_discovery_uses_only_the_wifi_hardware_port(monkeypatch) -> None:
    monkeypatch.setattr(module.platform, "system", lambda: "Darwin")

    def fake_run(command, **kwargs):
        if command[0].endswith("networksetup"):
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "Hardware Port: Ethernet\nDevice: en4\n\n"
                    "Hardware Port: Wi-Fi\nDevice: en0\n"
                ),
            )
        assert command[-1] == "en0"
        return SimpleNamespace(returncode=0, stdout="192.168.1.40\n")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    assert discover_lan_ipv4() == "192.168.1.40"


def test_macos_discovery_never_falls_back_to_a_vpn_address(monkeypatch) -> None:
    monkeypatch.setattr(module.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="Hardware Port: Ethernet\nDevice: en4\n",
        ),
    )

    assert discover_lan_ipv4() is None
