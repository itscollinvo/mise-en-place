import asyncio

import pytest

from mise.extraction.urls import (
    InvalidUrl,
    ensure_public_host,
    is_public_address,
    normalize_url,
    url_hash,
    youtube_video_id,
)


@pytest.mark.parametrize(
    ("raw", "platform", "expected"),
    [
        (
            "https://www.tiktok.com/@chef/video/123?is_from_webapp=1&sender_device=pc#x",
            "tiktok",
            "https://www.tiktok.com/@chef/video/123",
        ),
        (
            "HTTP://M.TikTok.com/@chef/video/123/",
            "tiktok",
            "https://www.tiktok.com/@chef/video/123",
        ),
        (
            "https://instagram.com/reel/AbC123/?igsh=xyz&utm_source=ig",
            "instagram",
            "https://www.instagram.com/reel/AbC123",
        ),
        (
            "https://m.facebook.com/watch/?v=999&mibextid=abc&fbclid=q",
            "facebook",
            "https://www.facebook.com/watch?v=999",
        ),
        ("https://fb.watch/abcDEF/", "facebook", "https://fb.watch/abcDEF"),
        (
            "https://youtu.be/dQw4w9WgXcQ?si=track&t=10",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ&feature=share&utm_medium=x",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://www.youtube.com/shorts/dQw4w9WgXcQ?si=a",
            "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        ),
        (
            "https://Example.com/Recipe/?b=2&a=1&utm_x=1",
            "web",
            "https://example.com/Recipe?a=1&b=2",
        ),
    ],
)
def test_normalize(raw: str, platform: str, expected: str) -> None:
    n = normalize_url(raw)
    assert (n.url, n.platform) == (expected, platform)
    assert n.url_hash == url_hash(expected)
    assert len(n.url_hash) == 64


def test_same_video_same_hash_across_forms() -> None:
    a = normalize_url("https://youtu.be/dQw4w9WgXcQ")
    b = normalize_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_campaign=z")
    assert a.url_hash == b.url_hash


def test_youtube_video_id() -> None:
    assert youtube_video_id(normalize_url("https://youtu.be/dQw4w9WgXcQ").url) == "dQw4w9WgXcQ"
    assert youtube_video_id("https://www.tiktok.com/@a/video/1") is None


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("", "invalid_url"),
        ("   ", "invalid_url"),
        ("ftp://www.tiktok.com/x", "unsupported_scheme"),
        ("javascript:alert(1)", "unsupported_scheme"),
        ("file:///etc/passwd", "unsupported_scheme"),
        ("www.tiktok.com/@a/video/1", "unsupported_scheme"),
        ("https://", "invalid_url"),
        ("https://user:pw@www.tiktok.com/x", "invalid_url"),
        ("https://www.tiktok.com:8080/x", "invalid_url"),
        ("https://www.tiktok.com/x y", "invalid_url"),
        ("https://example.com/" + "a" * 2100, "invalid_url"),
    ],
)
def test_rejects_bad_input(raw: str, code: str) -> None:
    with pytest.raises(InvalidUrl) as exc:
        normalize_url(raw)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "not-an-ip",
    ],
)
def test_non_public_addresses(addr: str) -> None:
    assert not is_public_address(addr)


@pytest.mark.parametrize("addr", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses(addr: str) -> None:
    assert is_public_address(addr)


def _resolver(*addrs: str):  # type: ignore[no-untyped-def]
    async def resolve(host: str) -> list[str]:
        return list(addrs)

    return resolve


def _check(host: str, resolver) -> None:  # type: ignore[no-untyped-def]
    asyncio.run(ensure_public_host(host, resolver))


def test_public_host_passes() -> None:
    _check("www.tiktok.com", _resolver("93.184.216.34", "2606:4700:4700::1111"))


def test_one_private_address_among_many_blocks() -> None:
    with pytest.raises(InvalidUrl) as exc:
        _check("rebind.example.com", _resolver("93.184.216.34", "10.0.0.8"))
    assert exc.value.code == "blocked_host"


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "[::1]", "::1"])
def test_ip_literals_never_hit_dns(host: str) -> None:
    async def boom(h: str) -> list[str]:
        raise AssertionError("resolver must not be called for IP literals")

    with pytest.raises(InvalidUrl):
        _check(host, boom)


@pytest.mark.parametrize("host", ["localhost", "db.internal", "printer.local", "x.localhost"])
def test_internal_names_blocked_without_dns(host: str) -> None:
    with pytest.raises(InvalidUrl) as exc:
        _check(host, _resolver("93.184.216.34"))
    assert exc.value.code == "blocked_host"


def test_decimal_ip_form_is_caught_through_resolution() -> None:
    with pytest.raises(InvalidUrl):
        _check("2130706433", _resolver("127.0.0.1"))


def test_unresolvable_and_empty_answers_blocked() -> None:
    async def fail(host: str) -> list[str]:
        raise OSError("nxdomain")

    with pytest.raises(InvalidUrl) as exc:
        _check("nope.example", fail)
    assert exc.value.code == "unresolvable_host"
    with pytest.raises(InvalidUrl):
        _check("nope.example", _resolver())
