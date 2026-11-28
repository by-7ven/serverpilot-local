"""Small networking helpers for local aliases and explicit LAN sharing."""

from __future__ import annotations

import hashlib
import ipaddress
import platform
import re
import socket
import subprocess
import unicodedata
from collections.abc import Iterable


_LAN_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_NON_SLUG_CHARACTERS = re.compile(r"[^a-z0-9]+")
_MAX_DNS_LABEL_LENGTH = 63


def slugify_localhost_alias(value: str, *, fallback: str = "projet") -> str:
    """Return a lowercase DNS label suitable for ``<slug>.localhost``."""
    ascii_value = (
        unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    )
    slug = _NON_SLUG_CHARACTERS.sub("-", ascii_value.casefold()).strip("-")
    if not slug:
        slug = _NON_SLUG_CHARACTERS.sub("-", fallback.casefold()).strip("-") or "projet"
    return slug[:_MAX_DNS_LABEL_LENGTH].rstrip("-") or "projet"


def unique_localhost_slug(
    value: str,
    *,
    identity: str,
    occupied: Iterable[str] = (),
) -> str:
    """Return a stable slug, adding a path-derived suffix on collision."""
    base = slugify_localhost_alias(value)
    reserved = {str(item).casefold() for item in occupied}
    if base.casefold() not in reserved:
        return base

    digest = hashlib.sha256(str(identity).encode("utf-8")).hexdigest()
    for suffix_length in range(8, len(digest) + 1, 4):
        suffix = digest[:suffix_length]
        prefix_length = _MAX_DNS_LABEL_LENGTH - len(suffix) - 1
        candidate = f"{base[:prefix_length].rstrip('-')}-{suffix}"
        if candidate.casefold() not in reserved:
            return candidate
    raise ValueError("Impossible de creer un alias localhost unique.")


def localhost_url(slug: str, port: int) -> str:
    """Build an HTTP URL with a valid ``.localhost`` alias and explicit port."""
    selected_port = _validate_port(port)
    selected_slug = slugify_localhost_alias(slug)
    return f"http://{selected_slug}.localhost:{selected_port}"


def is_lan_ipv4(value: str) -> bool:
    """Return whether a value is an RFC 1918 unicast IPv4 address."""
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return False
    return isinstance(address, ipaddress.IPv4Address) and any(
        address in network for network in _LAN_NETWORKS
    )


def select_lan_ipv4(candidates: Iterable[str]) -> str | None:
    """Select the first safe private IPv4 address from explicit candidates."""
    for candidate in candidates:
        normalized = str(candidate).strip()
        if is_lan_ipv4(normalized):
            return normalized
    return None


def discover_lan_ipv4(candidates: Iterable[str] | None = None) -> str | None:
    """Discover a safe LAN address without sending network data.

    On macOS, only the active Wi-Fi hardware interface is accepted so a VPN or
    Ethernet address is never advertised as a phone preview. Supplying candidates
    keeps discovery deterministic for callers and tests.
    """
    if candidates is not None:
        return select_lan_ipv4(candidates)

    if platform.system() == "Darwin":
        return _discover_macos_wifi_ipv4()

    discovered: list[str] = []
    route_socket: socket.socket | None = None
    try:
        route_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        route_socket.settimeout(0.2)
        route_socket.connect(("192.0.2.1", 80))
        discovered.append(str(route_socket.getsockname()[0]))
    except OSError:
        pass
    finally:
        if route_socket is not None:
            route_socket.close()

    try:
        for result in socket.getaddrinfo(
            socket.gethostname(),
            None,
            family=socket.AF_INET,
            type=socket.SOCK_DGRAM,
        ):
            discovered.append(str(result[4][0]))
    except OSError:
        pass
    return select_lan_ipv4(discovered)


def _discover_macos_wifi_ipv4() -> str | None:
    try:
        result = subprocess.run(
            ["/usr/sbin/networksetup", "-listallhardwareports"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    blocks = re.split(r"\n\s*\n", result.stdout)
    for block in blocks:
        normalized = (
            unicodedata.normalize("NFKD", block).encode("ascii", "ignore").decode("ascii")
        ).casefold()
        if "wi-fi" not in normalized and "airport" not in normalized:
            continue
        match = re.search(r"(?:device|peripherique)\s*:\s*(\S+)", normalized)
        if match is None:
            continue
        try:
            address = subprocess.run(
                ["/usr/sbin/ipconfig", "getifaddr", match.group(1)],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if address.returncode == 0 and is_lan_ipv4(address.stdout.strip()):
            return address.stdout.strip()
    return None


def lan_url(address: str, port: int) -> str:
    """Build an HTTP URL only for a safe RFC 1918 IPv4 address."""
    normalized = str(address).strip()
    if not is_lan_ipv4(normalized):
        raise ValueError("L'adresse doit être une adresse IPv4 privée du réseau local.")
    return f"http://{normalized}:{_validate_port(port)}"


def _validate_port(port: int) -> int:
    try:
        selected = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Le port doit etre un nombre entier.") from exc
    if not 1 <= selected <= 65535:
        raise ValueError("Le port doit etre compris entre 1 et 65535.")
    return selected
