"""Fetching a public web page safely.

Only http(s) on the standard ports, only hosts whose every address is public (no localhost,
private networks, link-local cloud metadata, multicast), at most 5 MB in 10 seconds, at most three
redirects, each checked again. The connection goes to the address that was checked (the name is
kept for TLS and the Host header), so a name that changes its answer between the check and the
request cannot point Janus at an internal machine.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from janus_api.knowledge.parse import Unreadable

MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 10.0
MAX_REDIRECTS = 3
PORTS = {"http": 80, "https": 443}
USER_AGENT = "JanusKnowledge/1.0 (+indexes pages a business added to its own knowledge)"
# Tests replace these; nothing else should.
transport: httpx.AsyncBaseTransport | None = None


@dataclass
class Page:
    url: str
    content_type: str
    charset: str | None
    data: bytes


def check_url(url: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, path with query) of a URL Janus may fetch, or Unreadable."""
    parts = urlsplit(url.strip())
    if parts.scheme not in PORTS:
        raise Unreadable("Only web pages that start with http:// or https:// can be added.")
    if parts.username or parts.password:
        raise Unreadable("Remove the user name and password from the link.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise Unreadable("This link has no website name.")
    port = parts.port or PORTS[parts.scheme]
    if port != PORTS[parts.scheme]:
        raise Unreadable("Only pages on the standard web ports (80 and 443) can be added.")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise Unreadable("Only public web pages can be added.")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not _public(str(literal)):
        raise Unreadable("Only public web pages can be added.")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return parts.scheme, host, port, path


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def resolve(host: str, port: int) -> list[str]:
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror as error:
        raise Unreadable("Janus could not find this website. Check the link.") from error
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _address(host: str, port: int) -> str:
    addresses = await resolve(host, port)
    if not addresses or not all(_public(a) for a in addresses):
        raise Unreadable("Only public web pages can be added.")
    return addresses[0]


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response | Page:
    scheme, host, port, path = check_url(url)
    address = await _address(host, port)
    literal = f"[{address}]" if ":" in address else address
    base, _, query = path.partition("?")
    target = urlunsplit((scheme, literal, base, query, ""))
    request = client.build_request(
        "GET",
        target,
        headers={"Host": host, "User-Agent": USER_AGENT, "Accept": "text/html, text/plain, */*"},
        extensions={"sni_hostname": host} if scheme == "https" else {},
    )
    response = await client.send(request, stream=True)
    if response.is_redirect:
        await response.aclose()
        return response
    try:
        if response.status_code >= 400:
            raise Unreadable(f"The website answered {response.status_code}; check the link.")
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BYTES:
            raise Unreadable("This page is larger than 5 MB.")
        body = bytearray()
        async for part in response.aiter_bytes():
            body += part
            if len(body) > MAX_BYTES:
                raise Unreadable("This page is larger than 5 MB.")
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        return Page(url, kind, response.charset_encoding, bytes(body))
    finally:
        await response.aclose()


async def fetch(url: str) -> Page:
    """The page at a public URL, following up to three redirects, each checked again."""
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx.AsyncClient(
                transport=transport,
                timeout=TIMEOUT,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                current = url
                for _ in range(MAX_REDIRECTS + 1):
                    result = await _get(client, current)
                    if isinstance(result, Page):
                        return result
                    location = result.headers.get("location")
                    if not location:
                        raise Unreadable("The website redirected without saying where.")
                    current = urljoin(current, location)
                raise Unreadable("The page redirects too many times.")
    except TimeoutError as error:
        raise Unreadable("The website took longer than 10 seconds to answer.") from error
    except httpx.HTTPError as error:
        raise Unreadable("Janus could not reach this website. Check the link.") from error
