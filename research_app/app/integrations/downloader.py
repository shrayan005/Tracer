"""
Safe downloader (integration layer, step 4.3): fetch a full-text file from a URL we did not choose.

The URLs come from outside (APIs today, users tomorrow), so every download is treated as untrusted:

  SSRF guard   A URL like http://169.254.169.254/ (cloud server secrets) or http://localhost:5433
               would make OUR server fetch something private. So before EVERY request, including
               each redirect hop, the host is resolved and ALL its addresses must be public internet
               addresses. Only http/https on ports 80/443. Redirects are followed by hand (max 5),
               because an automatic redirect could jump to a private address unchecked.
  Size limit   streamed in pieces; stops as soon as it passes the limit (a 5 GB "PDF" is refused
               without ever being held in memory).
  Time limit   one deadline for the whole download, redirects included.
  Type check   the bytes must really be what we expected: a PDF starts with "%PDF-", JATS XML with
               "<?xml"/"<article". Publishers often answer with an HTML login page instead.

Known limit (documented, not hidden): the address is checked, then httpx resolves the name again
to connect. A hostile DNS server could answer differently the second time ("DNS rebinding").
Fully closing that needs connecting to the checked IP itself; for public paper sites the risk is low.
"""

import asyncio
import html
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx

from app.domain.errors import DownloadError
from app.integrations.sources.base import USER_AGENT

Kind = Literal["pdf", "xml"]
Resolver = Callable[[str, int], Awaitable[list[str]]]     # (host, port) -> IP addresses

ALLOWED_PORTS = {"http": 80, "https": 443}
MAX_REDIRECTS = 5
PAGE_MAX_BYTES = 3 * 1024 * 1024      # a landing page (HTML) is read only to find its PDF link
CONTENT_TYPES = {"pdf": "application/pdf", "xml": "application/xml"}


@dataclass
class Downloaded:
    data: bytes
    kind: Kind
    content_type: str
    final_url: str                    # after redirects (what we actually fetched)


async def system_resolver(host: str, port: int) -> list[str]:
    """Ask the operating system's DNS for all addresses of a host (async, does not block the loop)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list({info[4][0] for info in infos})


class SafeDownloader:
    def __init__(self, client: httpx.AsyncClient, *, max_bytes: int = 50 * 1024 * 1024,
                 timeout_s: float = 60.0, resolver: Resolver = system_resolver):
        self.client = client              # the SHARED async HTTP client (redirects handled here, by hand)
        self.max_bytes = max_bytes
        self.timeout_s = timeout_s
        self.resolver = resolver          # injectable: tests use a fake DNS

    async def download(self, url: str, expect: Kind) -> Downloaded:
        try:
            return await asyncio.wait_for(self._download(url, expect), timeout=self.timeout_s)
        except TimeoutError:
            raise DownloadError(url, f"timed out after {self.timeout_s:.0f}s") from None
        except httpx.HTTPError as e:
            raise DownloadError(url, f"network error: {type(e).__name__}") from e

    async def download_via_landing(self, url: str) -> Downloaded:
        """An open-access LANDING page (no direct PDF link known): read the PDF address the page itself publishes
        for indexers (<meta name="citation_pdf_url">, the Google Scholar tag used by repositories and journal
        platforms), then download that PDF. Same safety checks and one deadline for both requests."""
        try:
            return await asyncio.wait_for(self._via_landing(url), timeout=self.timeout_s)
        except TimeoutError:
            raise DownloadError(url, f"timed out after {self.timeout_s:.0f}s") from None
        except httpx.HTTPError as e:
            raise DownloadError(url, f"network error: {type(e).__name__}") from e

    async def _via_landing(self, url: str) -> Downloaded:
        # the full file limit, not the page cap: a landing URL often redirects straight to a PDF bigger than a
        # page may be (a 5 MB PDF failed as "too large" and was remembered as a permanent miss)
        page, final_url = await self._fetch(url, page_max_bytes=PAGE_MAX_BYTES)
        if sniff(page) == "pdf":                                   # the "landing page" was the PDF itself
            return Downloaded(data=page, kind="pdf", content_type=CONTENT_TYPES["pdf"], final_url=final_url)
        pdf_url = citation_pdf_url(page, final_url)
        if pdf_url is None:
            raise DownloadError(url, "landing page names no PDF (no citation_pdf_url)")
        return await self._download(pdf_url, "pdf")

    async def _fetch(self, url: str, *, page_max_bytes: int | None = None) -> tuple[bytes, str]:
        """GET with the SSRF guard on every hop, redirects by hand, the size limit. Returns (bytes, final url).
        page_max_bytes: the smaller cap for anything that is NOT a PDF (checked once its first bytes are in)."""
        for _ in range(MAX_REDIRECTS + 1):
            await self._check_url(url)
            async with self.client.stream("GET", url, follow_redirects=False,
                                          headers={"User-Agent": USER_AGENT}) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise DownloadError(url, "redirect without a location")
                    url = urljoin(url, location)              # relative redirects are allowed
                    continue                                  # the new URL is checked at the loop start
                if response.status_code != 200:
                    raise DownloadError(url, f"HTTP {response.status_code}")
                return await self._read_limited(response, url, page_max_bytes), url
        raise DownloadError(url, f"more than {MAX_REDIRECTS} redirects")

    async def _download(self, url: str, expect: Kind) -> Downloaded:
        data, url = await self._fetch(url)
        kind = sniff(data)
        if kind != expect:
            found = kind or ("an HTML page" if looks_like_html(data) else "an unknown file type")
            raise DownloadError(url, f"expected {expect}, got {found}")
        if kind == "xml" and b"<body" not in data:
            # PubMed Central sends only the metadata of an article its publisher won't let it share as XML:
            # stored, it would block the paper's PDF links (the first successful download wins)
            raise DownloadError(url, "XML without the article body (full text not shared as XML)")
        return Downloaded(data=data, kind=kind, content_type=CONTENT_TYPES[kind], final_url=url)

    async def _check_url(self, url: str) -> None:
        """The SSRF guard: scheme, port, and every resolved address must be public."""
        parts = urlsplit(url)
        if parts.scheme not in ALLOWED_PORTS:
            raise DownloadError(url, f"scheme '{parts.scheme}' not allowed")
        if not parts.hostname:
            raise DownloadError(url, "no host in URL")
        if parts.username or parts.password:
            raise DownloadError(url, "credentials in URL not allowed")
        port = parts.port or ALLOWED_PORTS[parts.scheme]
        if port not in ALLOWED_PORTS.values():
            raise DownloadError(url, f"port {port} not allowed")
        try:
            addresses = await self.resolver(parts.hostname, port)
        except OSError as e:
            raise DownloadError(url, f"cannot resolve host: {e}") from e
        if not addresses:
            raise DownloadError(url, "host has no addresses")
        for address in addresses:
            ip = ipaddress.ip_address(address.split("%")[0])          # strip an IPv6 zone like %eth0
            if not ip.is_global or ip.is_multicast:
                raise DownloadError(url, f"blocked non-public address {ip}")

    async def _read_limited(self, response: httpx.Response, url: str, page_max_bytes: int | None = None) -> bytes:
        """The body, up to self.max_bytes. With page_max_bytes, a body that turns out NOT to be a PDF (sniffed from
        its first SNIFF_BYTES) is held to that smaller cap: an HTML page is never read to 50 MB."""
        limit = self.max_bytes
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise DownloadError(url, f"too large ({int(declared) // 1_000_000} MB declared)")
        chunks, total, sniffed = [], 0, page_max_bytes is None
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            chunks.append(chunk)
            if not sniffed and total >= SNIFF_BYTES:
                sniffed, limit = True, _limit_for(b"".join(chunks), self.max_bytes, page_max_bytes)
            if total > limit:                             # the declared size can lie: count ourselves
                raise _too_large(url, limit, page=limit != self.max_bytes)
        return b"".join(chunks)                          # under SNIFF_BYTES in all: below any cap


SNIFF_BYTES = 2048                    # enough to tell a PDF ("%PDF-" in the first 1024 bytes) from a page


def _limit_for(head: bytes, max_bytes: int, page_max_bytes: int | None) -> int:
    return max_bytes if page_max_bytes is None or sniff(head) == "pdf" else min(max_bytes, page_max_bytes)


def _too_large(url: str, limit: int, *, page: bool) -> DownloadError:
    what = "landing page too large" if page else "too large"
    return DownloadError(url, f"{what} (over {limit // 1_000_000} MB)")


META_TAG = re.compile(rb"<meta\b[^>]*>", re.IGNORECASE)
PDF_META_NAME = re.compile(rb"""\bname\s*=\s*["']citation_pdf_url["']""", re.IGNORECASE)
META_CONTENT = re.compile(rb"""\bcontent\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def citation_pdf_url(page: bytes, page_url: str) -> str | None:
    """The PDF address a landing page publishes for indexers: <meta name="citation_pdf_url" content="...">
    (any attribute order, relative URLs resolved against the page). None if the page names none."""
    for tag in META_TAG.findall(page):
        if PDF_META_NAME.search(tag) and (content := META_CONTENT.search(tag)):
            return urljoin(page_url, html.unescape(content.group(1).decode("utf-8", "replace")).strip())
    return None


def sniff(data: bytes) -> Kind | None:
    """What the bytes really are, from their first bytes (never trust the server's Content-Type)."""
    if b"%PDF-" in data[:1024]:                           # the PDF spec allows a little junk before it
        return "pdf"
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()     # skip a BOM and whitespace
    if looks_like_html(data):
        return None
    if head.startswith(b"<?xml") or head.startswith(b"<!doctype article") or head.startswith(b"<article"):
        return "xml"
    return None


def looks_like_html(data: bytes) -> bool:
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<html" in head[:300]
