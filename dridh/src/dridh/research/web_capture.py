"""Fetching a web page for evidence, safely.

* ``http`` and ``https`` only; size, content-type and time limits; no cookies, credentials or local headers sent.
* **Connects only to the address it checked.** The host name is resolved once; if **any** address it resolves to is
  loopback, private, link-local, reserved, multicast, unspecified, shared (CGNAT) or a cloud metadata address (IPv4
  and IPv6, including IPv4-mapped IPv6), the fetch is refused. Otherwise the connection is opened to that exact
  address, with the original host name for the ``Host`` header and for TLS (SNI and certificate checking), so a second
  DNS answer can never redirect it (DNS rebinding).
* Host names written as numbers in other notations (decimal, octal, hexadecimal, shortened) are refused outright.
* **Every redirect** goes through the same resolve-check-connect step, up to a limit.
* Proxy settings from the environment are never used. A proxy is used only when configured in ``dridh.yaml``
  (``research.web.proxy``), with its credentials read from the named environment variable and never written anywhere;
  the proxy then resolves names, so literal private addresses and names resolving to them locally are still refused
  before anything is sent, and every capture made through it is marked.
* Active content is dropped and the text normalised before it is hashed.
"""

from __future__ import annotations

import base64
import functools
import http.client
import ipaddress
import os
import re
import socket
import ssl
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from dridh.common.errors import DridhError, ErrorCode

USER_AGENT = "dridh-research"
ELSEWHERE = "The site refuses to be read this way; nothing is wrong here. Look for the same fact in another source, or open the page in the browser when the plan has it."
GONE = "There is no such page. Search for its new address, or use another source."
TEXT_TYPES = ("application/rdap+json", "application/sparql-results+json", "text/html", "application/xhtml+xml", "text/plain", "application/json", "text/markdown", "application/pdf")
METADATA = {ipaddress.ip_address(a) for a in ("169.254.169.254", "169.254.170.2", "100.100.100.200", "168.63.129.16",
                                              "fd00:ec2::254")}
SHARED = ipaddress.ip_network("100.64.0.0/10")
_NUMERIC_HOST = re.compile(r"^(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+)){0,3}$", re.IGNORECASE)

Resolver = Callable[[str, int], list[str]]


def _refused(message: str, *details: str) -> DridhError:
    return DridhError(ErrorCode.AUTHORIZATION_DENIED, message, details=details,
                      recovery="Only public web pages can be captured.")


def forbidden(address: str) -> str | None:
    """Why an address may not be contacted, or None."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return forbidden(str(ip.ipv4_mapped))
    if ip in METADATA:
        return "a cloud metadata address"
    for flag, why in (("is_loopback", "loopback"), ("is_private", "private"), ("is_link_local", "link-local"),
                      ("is_reserved", "reserved"), ("is_multicast", "multicast"), ("is_unspecified", "unspecified")):
        if getattr(ip, flag):
            return why
    if isinstance(ip, ipaddress.IPv4Address) and ip in SHARED:
        return "shared address space"
    if isinstance(ip, ipaddress.IPv6Address) and (ip.sixtofour or ip.teredo):
        return "a tunnelled address"
    return None


def system_resolver(host: str, port: int) -> list[str]:
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
    except socket.gaierror:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The host name could not be resolved.", details=(host,)) from None


def check_url(url: str, resolver: Resolver, *, proxied: bool = False) -> tuple[str, str, int, str | None]:
    """(scheme, host, port, checked address). With a proxy the address is None: the proxy resolves the name, but a
    literal private address, or a name resolving to one here, is still refused first."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise _refused("Only http and https pages can be captured.", url)
    if parsed.username or parsed.password:
        raise _refused("URLs with credentials are refused.", url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise _refused("The URL has no host.", url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
        if _NUMERIC_HOST.match(host):
            raise _refused("Numeric host names in other notations are refused.", host) from None
    if literal is not None:
        why = forbidden(str(literal))
        if why:
            raise _refused(f"The address is {why}.", host)
        return parsed.scheme, host, port, None if proxied else str(literal)
    try:
        addresses = resolver(host, port)
    except DridhError:
        if proxied:
            return parsed.scheme, host, port, None  # the proxy may resolve names this machine cannot
        raise
    if not addresses and not proxied:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The host name has no address.", details=(host,))
    for address in addresses:
        why = forbidden(address)
        if why:
            raise _refused(f"{host} resolves to {why} address {address}.", host)
    return parsed.scheme, host, port, None if proxied else addresses[0]


class _Pinned(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: str, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


class _PinnedTLS(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: str, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)  # SNI and certificate check by name


@dataclass
class Fetched:
    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    redirects: list[str] = field(default_factory=list)
    via_proxy: bool = False


@dataclass
class ProxySettings:
    url: str
    credentials: str | None = None  # "user:password", read from the environment variable named in dridh.yaml


def proxy_from_config(config: Any) -> ProxySettings | None:
    proxy = config.web.proxy
    if not proxy.url:
        return None
    credentials = os.environ.get(proxy.credentials_env) if proxy.credentials_env else None
    return ProxySettings(url=proxy.url, credentials=credentials)


Opener = Callable[[str, str, int, str | None, str, dict[str, str], float, "ProxySettings | None"], http.client.HTTPResponse]


def _open(scheme: str, host: str, port: int, address: str | None, path: str, headers: dict[str, str], timeout: float,
          proxy: ProxySettings | None) -> http.client.HTTPResponse:
    if proxy is not None:
        parsed = urlparse(proxy.url)
        tunnel_headers = {}
        if proxy.credentials:
            tunnel_headers["Proxy-Authorization"] = "Basic " + base64.b64encode(proxy.credentials.encode()).decode()
        connection: http.client.HTTPConnection
        if scheme == "https":
            connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 8080, timeout=timeout,
                                                     context=ssl.create_default_context())
            connection.set_tunnel(host, port, headers=tunnel_headers)
        else:
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 8080, timeout=timeout)
            path = f"http://{host}:{port}{path}"
            headers = {**headers, **tunnel_headers}
    else:
        assert address is not None
        connection = (_PinnedTLS if scheme == "https" else _Pinned)(host, port, address, timeout)
    connection.request("GET", path, headers=headers)
    return connection.getresponse()


def fetch(url: str, *, resolver: Resolver = system_resolver, opener: Opener = _open, max_bytes: int = 5_000_000,
          timeout: float = 20.0, max_redirects: int = 5, proxy: ProxySettings | None = None) -> Fetched:
    """Fetch a public page with every check above. Never sends cookies or credentials of this machine."""
    current, redirects = url, []
    for _ in range(max_redirects + 1):
        scheme, host, port, address = check_url(current, resolver, proxied=proxy is not None)
        parsed = urlparse(current)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        headers = {"Host": host if port in (80, 443) else f"{host}:{port}", "User-Agent": USER_AGENT,
                   "Accept": "text/html,application/xhtml+xml,text/plain,application/json,application/pdf;q=0.9,*/*;q=0.8",
                   "Accept-Encoding": "identity", "Connection": "close"}
        try:
            response = opener(scheme, host, port, address, path, headers, timeout, proxy)
        except (OSError, http.client.HTTPException) as exc:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The page could not be fetched.",
                             details=(current, type(exc).__name__), recovery=ELSEWHERE) from None
        if response.status in (301, 302, 303, 307, 308):
            location = response.getheader("Location")
            response.close()
            if not location:
                raise DridhError(ErrorCode.VALIDATION_FAILED, "A redirect without a location.", details=(current,))
            redirects.append(current)
            current = urljoin(current, location)
            continue
        if response.status != 200:
            response.close()
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, f"The page answered {response.status}.", details=(current,), recovery=ELSEWHERE if response.status != 404 else GONE)
        content_type = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if content_type not in TEXT_TYPES:
            response.close()
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Only text pages and PDFs can be captured.",
                             details=(current, content_type or "no content type"))
        declared = response.getheader("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            response.close()
            raise DridhError(ErrorCode.VALIDATION_FAILED, "The page is larger than the capture limit.",
                             details=(current, f"{declared} bytes, limit {max_bytes}"))
        body = response.read(max_bytes + 1)
        response.close()
        if len(body) > max_bytes:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "The page is larger than the capture limit.",
                             details=(current, f"limit {max_bytes} bytes"))
        return Fetched(url=url, final_url=current, status=200, content_type=content_type, body=body,
                       redirects=redirects, via_proxy=proxy is not None)
    raise DridhError(ErrorCode.VALIDATION_FAILED, "Too many redirects.", details=(url, f"limit {max_redirects}"))


# --------------------------------------------------------------------------------------------- the text


class _Text(HTMLParser):
    """Plain HTML-to-text, used without the research-web extra: scripts, styles and other active content dropped."""

    SKIP = {"script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas", "head"}
    BLOCK = {"p", "div", "section", "article", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "table", "header",
             "footer", "main", "aside", "blockquote", "dd", "dt"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def normalise(text: str) -> str:
    """NFKC, no control characters, whitespace collapsed within lines, blank lines collapsed."""
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or unicodedata.category(ch)[0] != "C")
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip() + "\n"


def extract(fetched: Fetched) -> tuple[str, dict[str, Any]]:
    """The page's main text, normalised, and what the extraction found (title, publication date when stated)."""
    meta: dict[str, Any] = {"extractor": "plain"}
    if fetched.content_type == "application/pdf":
        try:
            import io

            from pypdf import PdfReader
        except ImportError:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The PDF reader (pypdf) is not available.",
                             recovery="Reinstall Dridh; pypdf is a runtime dependency.") from None
        reader = PdfReader(io.BytesIO(fetched.body))
        meta = {"extractor": "pypdf", "pages": len(reader.pages)}
        return normalise("\n".join(page.extract_text() or "" for page in reader.pages)), meta
    text = fetched.body.decode("utf-8", errors="replace")
    if fetched.content_type in ("text/html", "application/xhtml+xml"):
        try:
            import trafilatura

            main = trafilatura.extract(text, include_comments=False, include_tables=True, favor_recall=True)
            found = trafilatura.extract_metadata(text)
            if main:
                meta = {"extractor": "trafilatura", "title": page_title(getattr(found, "title", None)), "published": getattr(found, "date", None),
                        "site": getattr(found, "sitename", None), "author": getattr(found, "author", None)}
                return normalise(main), meta
        except ImportError:
            pass
        parser = _Text()
        parser.feed(text)
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        meta = {"extractor": "plain", "title": page_title(title.group(1)) if title else None}
        return normalise("".join(parser.parts)), meta
    return normalise(text), meta


def page_title(raw: str | None) -> str | None:
    """A page's title as a reader sees it: HTML entities decoded (a raw <title> carries "&amp;" for "&"), whitespace
    collapsed. Decoded until stable, for pages that encode twice."""
    if not raw:
        return None
    import html

    text = str(raw)
    for _ in range(3):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    return " ".join(normalise(text).split()) or None


@functools.cache
def _suffixes() -> Any:
    """Reads the whole list of internet endings, which takes a good part of a second in all: once is enough."""
    try:
        import tldextract
    except ImportError:
        return None
    return tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


@functools.lru_cache(maxsize=4096)
def registered_domain(host: str) -> str:
    """The registrable domain (example.co.uk) from a bundled Public Suffix List snapshot, offline."""
    if (extractor := _suffixes()) is not None:
        parts = extractor(host)
        if parts.domain and parts.suffix:
            return f"{parts.domain}.{parts.suffix}".lower()
    labels = host.lower().rstrip(".").split(".")
    return ".".join(labels[-3:]) if len(labels) >= 3 and len(labels[-1]) == 2 and len(labels[-2]) <= 3 else ".".join(labels[-2:])
