"""Fetch a recipe web page (SSD 4.2, 10.1): http(s) only, DNS checked for every hop, at most 3
redirects, 10 s, 5 MB, text/html only. Connections use the addresses checked for that hop.
No cookies are sent. Page content is never logged.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urljoin

import httpx

from mise.extraction.errors import SourceError
from mise.extraction.urls import InvalidUrl, Resolver, ensure_public_host, system_resolver
from mise.jobs.errors import TransientJobError

USER_AGENT = "MisePlanner/0.1 (+recipe import)"
TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 3
MAX_BYTES = 5 * 1024 * 1024
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.\-:]+)", re.IGNORECASE)
_HINT = "Paste the recipe text instead."


def _check_hop(url: httpx.URL) -> None:
    if url.scheme not in ("http", "https"):
        raise InvalidUrl("unsupported_scheme", "Only http and https links can be imported.")
    if url.userinfo:
        raise InvalidUrl("invalid_url", "Links with embedded credentials are not allowed.")
    if url.port not in (None, 80, 443):
        raise InvalidUrl("invalid_url", "Links with a custom port are not allowed.")


async def _read_capped(response: httpx.Response) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BYTES:
        raise SourceError("FETCH_FAILED", f"That page is too large to import. {_HINT}")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > MAX_BYTES:
            raise SourceError("FETCH_FAILED", f"That page is too large to import. {_HINT}")
    return bytes(body)


def _decode(body: bytes, content_type: str) -> str:
    m = _CHARSET.search(content_type)
    try:
        return body.decode(m.group(1) if m else "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


@asynccontextmanager
async def _open_page(
    url: httpx.URL, addresses: list[str], transport: httpx.AsyncBaseTransport | None
) -> AsyncIterator[httpx.Response]:
    # A fresh client per hop keeps cookies and connections scoped to the original host.
    async with httpx.AsyncClient(
        transport=transport,
        timeout=TIMEOUT_SECONDS,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    ) as client:
        for index, address in enumerate(addresses):
            request = client.build_request(
                "GET",
                url.copy_with(host=address),
                headers={"Host": url.netloc.decode("ascii")},
                # Keep TLS verification tied to the site's name while dialing the numeric IP.
                extensions={"sni_hostname": url.raw_host.decode("ascii").rstrip(".")},
            )
            try:
                response = await client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(addresses) - 1:
                    raise
                continue
            try:
                yield response
            finally:
                await response.aclose()
            return


async def _fetch(url: str, resolver: Resolver, transport: httpx.AsyncBaseTransport | None) -> str:
    current = httpx.URL(url)
    for hop in range(MAX_REDIRECTS + 1):
        try:
            _check_hop(current)
            addresses = await ensure_public_host(current.host, resolver)
        except InvalidUrl as exc:
            raise SourceError("UNSUPPORTED_URL", str(exc)) from None
        async with _open_page(current, addresses, transport) as response:
            status = response.status_code
            if status in _REDIRECT_CODES:
                location = response.headers.get("location")
                if not location or hop == MAX_REDIRECTS:
                    raise SourceError(
                        "FETCH_FAILED", f"That link redirects too many times. {_HINT}"
                    )
                current = httpx.URL(urljoin(str(current), location))
                continue
            if status == 429 or status >= 500 or status == 408:
                raise TransientJobError(f"web page returned {status}")
            if status >= 400 or status < 200:
                raise SourceError(
                    "FETCH_FAILED", f"That page could not be opened ({status}). {_HINT}"
                )
            ctype = response.headers.get("content-type", "")
            if ctype.split(";")[0].strip().lower() != "text/html":
                raise SourceError("FETCH_FAILED", f"That link is not a web page. {_HINT}")
            return _decode(await _read_capped(response), ctype)
    raise SourceError(
        "FETCH_FAILED", f"That link redirects too many times. {_HINT}"
    )  # pragma: no cover


async def fetch_page(
    url: str,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """The page HTML. Raises SourceError (permanent) or TransientJobError (retried).

    `transport` exists for tests (httpx.MockTransport); production uses the default.
    """
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            return await _fetch(url, resolver, transport)
    except TimeoutError:
        raise TransientJobError("web page fetch timed out") from None
    except httpx.InvalidURL:
        raise SourceError("UNSUPPORTED_URL", "That link is not valid.") from None
    except httpx.HTTPError as exc:
        raise TransientJobError(f"web page unreachable ({type(exc).__name__})") from None
