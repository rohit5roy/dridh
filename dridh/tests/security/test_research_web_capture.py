"""R8 security: address-pinned web capture, redirects, proxies and limits (RESEARCH.md §7; tests in §14)."""
from __future__ import annotations

import io
import socket

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import web_capture
from dridh.research.web_capture import ProxySettings, check_url, extract, fetch, forbidden, normalise


class Response:
    def __init__(self, status: int = 200, body: bytes = b"<html><body><p>Hello world</p></body></html>",
                 headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = io.BytesIO(body)
        self._headers = {"Content-Type": "text/html; charset=utf-8", **(headers or {})}

    def getheader(self, name: str, default: str | None = None) -> str | None:
        return self._headers.get(name, default)

    def read(self, limit: int = -1) -> bytes:
        return self._body.read(limit)

    def close(self) -> None:
        pass


class Net:
    """A scripted resolver and opener: records every resolution and connection."""

    def __init__(self, answers: dict[str, list[list[str]]], pages: dict[str, Response] | None = None) -> None:
        self.answers = {host: list(seq) for host, seq in answers.items()}
        self.pages = pages or {}
        self.resolved: list[str] = []
        self.connected: list[tuple[str, str | None, str]] = []

    def resolve(self, host: str, port: int) -> list[str]:
        self.resolved.append(host)
        sequence = self.answers[host]
        return sequence.pop(0) if len(sequence) > 1 else sequence[0]

    def open(self, scheme, host, port, address, path, headers, timeout, proxy):  # noqa: ANN001
        self.connected.append((host, address, path))
        assert "Cookie" not in headers and "Authorization" not in headers
        return self.pages.get(f"{host}{path}", Response())


def run(url: str, net: Net, **kwargs):
    return fetch(url, resolver=net.resolve, opener=net.open, **kwargs)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                                     "100.64.0.1", "224.0.0.1", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
                                     "::ffff:169.254.169.254", "fd00:ec2::254", "100.100.100.200"])
def test_private_loopback_link_local_metadata_and_mapped_addresses_are_forbidden(address: str) -> None:
    assert forbidden(address) is not None


@pytest.mark.parametrize("address", ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert forbidden(address) is None


@pytest.mark.parametrize("url", ["http://2130706433/", "http://0177.0.0.1/", "http://0x7f.0.0.1/", "http://127.1/",
                                 "http://0x7f000001/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
                                 "file:///etc/passwd", "ftp://example.com/", "http://user:pass@example.com/",
                                 "http://[::ffff:10.0.0.1]/"])
def test_dangerous_urls_are_refused_before_any_connection(url: str) -> None:
    net = Net({})
    with pytest.raises(DridhError):
        run(url, net)
    assert net.connected == []


def test_a_name_resolving_to_any_private_address_is_refused() -> None:
    net = Net({"mixed.example": [["93.184.215.14", "10.0.0.5"]]})
    with pytest.raises(DridhError, match="private"):
        run("https://mixed.example/", net)
    assert net.connected == []


def test_dns_rebinding_cannot_redirect_the_connection() -> None:
    """The first answer is public and is the address connected to; a second answer (private) is never asked for."""
    net = Net({"rebind.example": [["93.184.215.14"], ["127.0.0.1"]]})
    fetched = run("https://rebind.example/page", net)
    assert fetched.final_url == "https://rebind.example/page"
    assert net.resolved == ["rebind.example"] and net.connected == [("rebind.example", "93.184.215.14", "/page")]


def test_the_pinned_connection_uses_the_checked_address_and_the_host_name_for_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []

    def fake_connect(address, timeout=None, *args):  # noqa: ANN001
        calls.append(address)
        return socket.socket()

    monkeypatch.setattr(web_capture.socket, "create_connection", fake_connect)
    connection = web_capture._Pinned("site.example", 80, "93.184.215.14", 5)
    connection.connect()
    connection.sock.close()
    assert calls == [("93.184.215.14", 80)] and connection.host == "site.example"


def test_every_redirect_is_checked_again_and_a_redirect_to_a_private_address_is_refused() -> None:
    net = Net({"public.example": [["93.184.215.14"]], "internal.example": [["10.0.0.7"]]},
              {"public.example/": Response(302, b"", {"Location": "http://internal.example/admin"})})
    with pytest.raises(DridhError, match="private"):
        run("https://public.example/", net)
    assert [c[0] for c in net.connected] == ["public.example"]


def test_redirects_are_followed_up_to_the_limit() -> None:
    loop = Response(302, b"", {"Location": "https://a.example/"})
    net = Net({"a.example": [["93.184.215.14"]]}, {"a.example/": loop})
    with pytest.raises(DridhError, match="Too many redirects"):
        run("https://a.example/", net, max_redirects=2)
    hop = Net({"a.example": [["93.184.215.14"]], "b.example": [["93.184.215.15"]]},
              {"a.example/": Response(301, b"", {"Location": "https://b.example/final"})})
    fetched = run("https://a.example/", hop)
    assert fetched.final_url == "https://b.example/final" and fetched.redirects == ["https://a.example/"]


def test_oversized_and_wrong_type_and_slow_responses_are_cut_off() -> None:
    big = Net({"big.example": [["93.184.215.14"]]}, {"big.example/": Response(body=b"x" * 2000)})
    with pytest.raises(DridhError, match="larger than the capture limit"):
        run("https://big.example/", big, max_bytes=1000)
    declared = Net({"big.example": [["93.184.215.14"]]}, {"big.example/": Response(headers={"Content-Length": "999999"})})
    with pytest.raises(DridhError, match="larger than the capture limit"):
        run("https://big.example/", declared, max_bytes=1000)
    binary = Net({"bin.example": [["93.184.215.14"]]}, {"bin.example/": Response(headers={"Content-Type": "application/zip"})})
    with pytest.raises(DridhError, match="Only text pages"):
        run("https://bin.example/", binary)

    def slow(*_args):
        raise TimeoutError("timed out")

    with pytest.raises(DridhError) as stalled:
        fetch("https://slow.example/", resolver=lambda h, p: ["93.184.215.14"], opener=slow)
    assert stalled.value.code is ErrorCode.DEPENDENCY_UNAVAILABLE


def test_environment_proxies_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://10.9.9.9:3128")
    proxies: list = []
    net = Net({"site.example": [["93.184.215.14"]]})

    def opener(*args):
        proxies.append(args[-1])
        return net.open(*args)

    fetched = fetch("https://site.example/", resolver=net.resolve, opener=opener)
    assert proxies == [None] and not fetched.via_proxy


def test_a_configured_proxy_is_used_marked_and_still_refuses_private_destinations() -> None:
    net = Net({"site.example": [["93.184.215.14"]], "lan.example": [["192.168.0.3"]]})
    proxy = ProxySettings(url="http://proxy.corp.example:3128", credentials="alice:secret")
    fetched = run("https://site.example/", net, proxy=proxy)
    assert fetched.via_proxy and net.connected == [("site.example", None, "/")]  # the proxy resolves the name
    for url in ("https://lan.example/", "http://10.0.0.1/", "http://[::1]/"):
        with pytest.raises(DridhError):
            run(url, net, proxy=proxy)


def test_text_is_normalised_and_active_content_dropped_before_hashing() -> None:
    html = (b"<html><head><title>T</title><script>alert(1)</script><style>p{}</style></head>"
            b"<body><p>Send  time\xc2\xa0optimisation</p><iframe>x</iframe><p>works</p></body></html>")
    text, _ = extract(web_capture.Fetched("u", "u", 200, "text/html", html))
    assert "alert" not in text and "p{}" not in text
    assert "Send time optimisation" in text and normalise(text) == text


def test_check_url_reports_the_checked_address() -> None:
    assert check_url("https://ok.example/x", lambda h, p: ["93.184.215.14"]) == ("https", "ok.example", 443, "93.184.215.14")
