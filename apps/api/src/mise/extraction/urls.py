"""Import URL validation, normalization and SSRF checks (SSD 4.2, 10.1).

`normalize_url` is pure (no network). `ensure_public_host` resolves DNS and rejects any host with
a non-public address; it takes the resolver as a parameter so tests never touch the network.
Short links (vm.tiktok.com, youtu.be, fb.watch) are not expanded with a HEAD request here: the
platform extractor follows them itself. youtu.be and youtube.com/shorts are rewritten to the
canonical watch URL so they share one cache key.
"""

import asyncio
import hashlib
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

Platform = Literal["tiktok", "instagram", "facebook", "youtube", "web"]

MAX_URL_LENGTH = 2048
_TRACKING_PARAMS = {
    "igsh", "igshid", "si", "_r", "is_from_webapp", "fbclid", "gclid", "feature", "pp",
    "sender_device", "web_id", "ref", "ref_src", "mibextid",
}  # fmt: skip
_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp")

_PLATFORM_HOSTS: dict[str, tuple[Platform, str]] = {
    # registrable domain -> (platform, canonical host)
    "tiktok.com": ("tiktok", "www.tiktok.com"),
    "instagram.com": ("instagram", "www.instagram.com"),
    "instagr.am": ("instagram", "www.instagram.com"),
    "facebook.com": ("facebook", "www.facebook.com"),
    "fb.watch": ("facebook", "fb.watch"),
    "youtube.com": ("youtube", "www.youtube.com"),
    "youtu.be": ("youtube", "www.youtube.com"),
}
# Subdomains that carry the same content as the bare host (m.youtube.com, vm.tiktok.com is NOT
# one of them: it is a short-link host and keeps its own name).
_ALIAS_SUBDOMAINS = {"www", "m", "mobile", "web", "mbasic", "music", "touch"}
_YT_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")


class InvalidUrl(ValueError):
    """The input is not an importable URL. `code` is a stable machine-readable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class NormalizedUrl:
    url: str
    platform: Platform
    url_hash: str
    host: str


def url_hash(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _match_platform(host: str) -> tuple[Platform, str, str] | None:
    """Return (platform, canonical host, matched registrable domain) or None."""
    for domain, (platform, canonical) in _PLATFORM_HOSTS.items():
        if host == domain:
            return platform, canonical, domain
        if host.endswith("." + domain):
            sub = host[: -len(domain) - 1]
            if all(part in _ALIAS_SUBDOMAINS for part in sub.split(".")):
                return platform, canonical, domain
            # Other subdomains (vm.tiktok.com, vt.tiktok.com, l.facebook.com ...) keep their name.
            return platform, host, domain
    return None


def _clean_query(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    kept = [
        (k, v)
        for k, v in pairs
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return sorted(kept)


def _valid_yt_id(value: str) -> bool:
    return 6 <= len(value) <= 20 and all(c in _YT_ID_CHARS for c in value)


def youtube_video_id(url: str) -> str | None:
    """The video id of a normalized YouTube watch URL, or None."""
    parts = urlsplit(url)
    if parts.path == "/watch":
        for k, v in parse_qsl(parts.query):
            if k == "v" and _valid_yt_id(v):
                return v
    return None


def normalize_url(raw: str) -> NormalizedUrl:
    """Validate and canonicalize an import URL. Raises InvalidUrl. No network access."""
    text = (raw or "").strip()
    if not text:
        raise InvalidUrl("invalid_url", "Enter a link to import.")
    if len(text) > MAX_URL_LENGTH:
        raise InvalidUrl("invalid_url", "That link is too long.")
    if any(ord(c) < 33 or ord(c) == 127 for c in text):
        raise InvalidUrl("invalid_url", "That link contains invalid characters.")
    try:
        parts = urlsplit(text)
        port = parts.port
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        raise InvalidUrl("invalid_url", "That does not look like a valid link.") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise InvalidUrl("unsupported_scheme", "Only http and https links can be imported.")
    if not host:
        raise InvalidUrl("invalid_url", "That link has no host name.")
    if parts.username is not None or parts.password is not None:
        raise InvalidUrl("invalid_url", "Links with embedded credentials are not allowed.")
    if port not in (None, 80, 443):
        raise InvalidUrl("invalid_url", "Links with a custom port are not allowed.")

    matched = _match_platform(host)
    platform: Platform
    if matched is None:
        platform, canonical, domain = "web", host, ""
    else:
        platform, canonical, domain = matched

    path = parts.path or "/"
    query = _clean_query(parse_qsl(parts.query, keep_blank_values=False))

    if platform == "youtube":
        video_id = _youtube_id_from(domain, path, query)
        if video_id is not None:
            path, query = "/watch", [("v", video_id)]
        else:
            query = [(k, v) for k, v in query if k in ("v", "list")]
    elif platform in ("tiktok", "instagram"):
        query = []  # the path alone identifies the post; every param is tracking noise
    elif platform == "facebook":
        query = [(k, v) for k, v in query if k in ("v", "story_fbid", "id", "fbid")]

    if len(path) > 1:
        path = path.rstrip("/") or "/"
    normalized = urlunsplit(("https", canonical, path, urlencode(query), ""))
    return NormalizedUrl(normalized, platform, url_hash(normalized), canonical)


def _youtube_id_from(domain: str, path: str, query: list[tuple[str, str]]) -> str | None:
    segments = [s for s in path.split("/") if s]
    candidate: str | None = None
    if domain == "youtu.be" and segments:
        candidate = segments[0]
    elif segments and segments[0] in ("shorts", "embed", "live", "v") and len(segments) > 1:
        candidate = segments[1]
    elif path == "/watch":
        candidate = dict(query).get("v")
    return candidate if candidate and _valid_yt_id(candidate) else None


# --- SSRF -----------------------------------------------------------------------------------

Resolver = Callable[[str], Awaitable[list[str]]]


async def system_resolver(host: str) -> list[str]:
    """Every A/AAAA address of `host` (blocking getaddrinfo run off the event loop)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def is_public_address(addr: str) -> bool:
    """True only for globally routable addresses. Private, loopback, link-local, CGNAT,
    multicast, reserved and unspecified ranges are all rejected (IPv4-mapped IPv6 is unwrapped)."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def ensure_public_host(host: str, resolver: Resolver = system_resolver) -> list[str]:
    """Return the resolved addresses after checking that every address is public."""
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        raise InvalidUrl("blocked_host", "That link points to a private address.")
    try:
        ipaddress.ip_address(host.strip("[]"))
        addresses = [host.strip("[]")]
    except ValueError:
        try:
            addresses = await resolver(host)
        except OSError:
            raise InvalidUrl("unresolvable_host", "That link's host could not be found.") from None
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise InvalidUrl("blocked_host", "That link points to a private address.")
    return addresses
