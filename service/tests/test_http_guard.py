"""The shared outbound-HTTP guard: address vetting, DNS pinning, caps, redirects, and TLS."""

from __future__ import annotations

import gzip
import io
import socket
import ssl
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

import pytest
import requests
import urllib3
from urllib3.exceptions import ConnectTimeoutError

from engage import http_guard
from engage.http_guard import (
    EgressPolicy,
    GuardError,
    ResponseTooLarge,
    check_declared_length,
    egress_policy_for,
    guarded_request,
    is_public_address,
    normalize_site_url,
    origin_of,
    parse_target,
    read_capped_body,
    resolve_pinned,
    url_is_under_site,
)
from engage.lti.services import _parse_url_origin
from engage.lti.views import _safe_origin
from local_server import RecordedRequest, StubResponse

PUBLIC_V4 = "93.184.216.34"
HOST = "lms.example.test"


def _resolves_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> mock.Mock:
    """Make every host name resolve to the given addresses.

    Args:
        monkeypatch: pytest monkeypatch fixture.
        *addresses: IP addresses the resolver should return, in order.

    Returns:
        The mock standing in for socket.getaddrinfo, for call assertions.
    """

    def fake(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port, 0, 0) if ":" in address else (address, port),
            )
            for address in addresses
        ]

    stub = mock.Mock(side_effect=fake)
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", stub)
    return stub


# ---------------------------------------------------------------------------------------------
# Helpers shared with stage 6
# ---------------------------------------------------------------------------------------------


def test_origin_of_compares_parsed_components_not_prefixes() -> None:
    """Default ports are filled in, case is ignored, and a longer host is a different origin."""
    assert origin_of("https://LMS.example.edu/x") == ("https", "lms.example.edu", 443)
    assert origin_of("http://lms.example.edu") == ("http", "lms.example.edu", 80)
    assert origin_of("https://lms.example.edu:8443/a") == ("https", "lms.example.edu", 8443)
    assert origin_of("https://lms.example.edu") != origin_of("https://lms.example.edu.attacker.io")
    assert origin_of("https://lms.example.edu") != origin_of("https://sub.lms.example.edu")
    assert origin_of("https://lms.example.edu") != origin_of("https://lms.example.edu:8443")
    assert origin_of("https://lms.example.edu") != origin_of("http://lms.example.edu")


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("HTTPS://LMS.EXAMPLE.EDU", "https://lms.example.edu"),
        ("https://lms.example.edu/", "https://lms.example.edu"),
        ("https://lms.example.edu///", "https://lms.example.edu"),
        ("https://lms.example.edu:443/", "https://lms.example.edu"),
        ("http://lms.example.edu:80/", "http://lms.example.edu"),
        ("https://lms.example.edu:8443/", "https://lms.example.edu:8443"),
        ("http://lms.example.edu:8080/Moodle/", "http://lms.example.edu:8080/Moodle"),
        ("https://lms.example.edu:80/moodle/", "https://lms.example.edu:80/moodle"),
        ("http://lms.example.edu:443/moodle", "http://lms.example.edu:443/moodle"),
        ("https://lms.example.edu/moodle/", "https://lms.example.edu/moodle"),
        ("https://lms.example.edu/sub/moodle///", "https://lms.example.edu/sub/moodle"),
        ("https://[2001:DB8::1]:443/moodle/", "https://[2001:db8::1]/moodle"),
        ("https://[2001:DB8::1]:9443/", "https://[2001:db8::1]:9443"),
        ("https://Bücher.example/moodle/", "https://xn--bcher-kva.example/moodle"),
    ],
)
def test_normalize_site_url_canonicalizes_valid_urls(raw_url: str, expected: str) -> None:
    """Case, default ports, trailing slashes, IPv6 brackets and IDNA hosts are normalized."""
    assert normalize_site_url(raw_url) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        None,
        123,
        "",
        "   ",
        " https://lms.example.edu",
        "https://lms.example.edu ",
        "https://lms.example.edu/moodle\t",
        "https://lms.example.edu/moodle\n",
        "https://lms.example.edu/moodle\x7f",
        "https://lms.example.edu\\moodle",
        "https://lms.example.edu/moodle?a=1",
        "https://lms.example.edu/moodle?",
        "https://lms.example.edu/moodle#frag",
        "https://lms.example.edu/moodle#",
        "https://user@lms.example.edu/moodle",
        "https://user:pw@lms.example.edu/moodle",
        "https://@lms.example.edu/moodle",
        "https://lms.example.edu@attacker.io/moodle",
        "ftp://lms.example.edu/moodle",
        "javascript:alert(1)",
        "//lms.example.edu/moodle",
        "/moodle",
        "https://",
        "https:///moodle",
        "https://lms.example.edu:0/moodle",
        "https://lms.example.edu:99999/moodle",
        "https://lms.example.edu:abc/moodle",
        "https://[::1/moodle",
        "https://bad..host.example/moodle",
        "https://lms.example.edu/a/../b",
        "https://lms.example.edu/a/..%2fb",
    ],
)
def test_normalize_site_url_rejects_invalid_inputs(bad_url: Any) -> None:
    """Malformed, non-http(s), userinfo, query, fragment, whitespace and port-0 URLs raise."""
    with pytest.raises(ValueError):
        normalize_site_url(bad_url)


@pytest.mark.parametrize(
    ("url", "site_url", "expected"),
    [
        ("https://lms.example.edu", "https://lms.example.edu", True),
        ("https://lms.example.edu/login", "https://lms.example.edu/", True),
        ("https://LMS.example.edu:443/a/b?x=1", "https://lms.example.edu", True),
        ("https://lms.example.edu/moodle", "https://lms.example.edu/moodle/", True),
        ("https://lms.example.edu/moodle/", "https://lms.example.edu/moodle", True),
        (
            "https://lms.example.edu/moodle/mod/lti/auth.php?id=5",
            "https://lms.example.edu/moodle/",
            True,
        ),
        ("https://lms.example.edu/moodle2", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/moodle2/auth", "https://lms.example.edu/moodle/", False),
        ("https://lms.example.edu/", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/other", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/moodle/../other", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/dept-a/..%2fdept-b", "https://lms.example.edu/dept-a", False),
        ("https://lms.example.edu/dept-a/%2e%2e%2fdept-b", "https://lms.example.edu/dept-a", False),
        ("https://lms.example.edu.attacker.io/moodle", "https://lms.example.edu/moodle", False),
        ("https://sub.lms.example.edu/moodle", "https://lms.example.edu/moodle", False),
        ("http://lms.example.edu/moodle", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu:8443/moodle", "https://lms.example.edu/moodle", False),
        ("https://user@lms.example.edu/moodle", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/moodle\\sub", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/moodle sub", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu:0/moodle", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu:99999/moodle", "https://lms.example.edu/moodle", False),
        ("not-a-url", "https://lms.example.edu/moodle", False),
        ("", "https://lms.example.edu/moodle", False),
        ("https://lms.example.edu/moodle", "https://lms.example.edu/moodle?x=1", False),
        ("https://[2001:db8::1]/moodle/launch", "https://[2001:DB8::1]:443/moodle/", True),
        ("https://bücher.example/moodle/launch", "https://xn--bcher-kva.example/moodle", True),
    ],
)
def test_url_is_under_site_enforces_origin_and_path_boundary(
    url: str, site_url: str, expected: bool
) -> None:
    """Site containment validates origin, scheme, port and segment boundary without prefix bugs."""
    assert url_is_under_site(url, site_url) is expected


# ---------------------------------------------------------------------------------------------
# Egress policy
# ---------------------------------------------------------------------------------------------

STRICT = EgressPolicy(allow_private=False, allow_http=False)
INTERNAL = EgressPolicy(allow_private=True, allow_http=True)


@pytest.mark.parametrize(
    ("url", "internal_base_url"),
    [
        ("http://lms:8000/api/courses/v1/courses/?page=2", "http://lms:8000"),
        ("http://LMS:8000/api", "http://lms:8000/"),
        ("http://10.0.0.5/api", "http://10.0.0.5"),
        (
            "https://school.example.edu/moodle/webservice/rest/server.php",
            "https://school.example.edu/moodle",
        ),
        ("https://lms.example.edu/api", "https://lms.example.edu:443"),
    ],
)
def test_egress_policy_opens_the_internal_site(
    settings: Any, url: str, internal_base_url: str
) -> None:
    """A URL under the configured internal site may be private and plain http."""
    settings.DEBUG = False
    assert egress_policy_for(url, internal_base_url=internal_base_url) == INTERNAL


@pytest.mark.parametrize(
    "url",
    [
        "http://lms:8000.evil.example/api",  # look-alike host
        "http://lms.evil.example:8000/api",
        "http://lms:80001/api",
        "http://lms:8001/api",  # another port
        "http://lms/api",  # default port
        "https://lms:8000/api",  # another scheme
        "ftp://lms:8000/api",
        "http://lms.:8000/api",  # trailing-dot host
        "http://lms:8000@evil.example/api",  # userinfo
        "http://user@lms:8000/api",
        "http://lms:8000\\@evil.example/api",
        "http://evil.example/http://lms:8000/api",
        "http://[::ffff:10.0.0.5]:8000/api",  # IPv4-mapped form of an internal address
        "http://lms:8000/moodle/../admin",
        "http://lms:8000/moodle/%2e%2e/admin",
        "http://lms:8000/moodle/%2E./admin",
        "http://lms:8000/moodle-evil/api",  # sibling of the path prefix
        "http://lms:8000/other",
        "//lms:8000/moodle",
        "/moodle",
        "",
    ],
)
def test_egress_policy_never_lends_the_internal_rules(settings: Any, url: str) -> None:
    """A URL that only resembles the internal site keeps the strict rules."""
    settings.DEBUG = False
    assert egress_policy_for(url, internal_base_url="http://lms:8000/moodle") == STRICT


def test_egress_policy_without_sites_is_strict(settings: Any) -> None:
    """Without a configured site nothing private or plain http is allowed."""
    settings.DEBUG = False
    assert egress_policy_for("http://lms:8000/api") == STRICT
    assert egress_policy_for("https://lms.example.edu/api") == STRICT
    assert egress_policy_for("http://lms:8000/api", internal_base_url="http://u:p@lms:8000") == (
        STRICT
    )


def test_egress_policy_http_site_still_needs_a_public_address(settings: Any) -> None:
    """A site that staff configured with http:// may use plain http, and nothing more."""
    settings.DEBUG = False
    site = "http://lms.example.edu"
    assert egress_policy_for(f"{site}/api", http_base_url=site) == EgressPolicy(
        allow_private=False, allow_http=True
    )
    assert egress_policy_for("http://lms.example.edu.evil.example/", http_base_url=site) == STRICT


@pytest.mark.parametrize("private_hosts", [False, True])
def test_egress_policy_debug_switches(settings: Any, private_hosts: bool) -> None:
    """DEBUG allows plain http; private addresses also need ENGAGE_DR_ALLOW_PRIVATE_HOSTS."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = private_hosts
    assert egress_policy_for("http://localhost:8080/api") == EgressPolicy(
        allow_private=private_hosts, allow_http=True
    )
    settings.DEBUG = False
    assert egress_policy_for("http://localhost:8080/api") == STRICT


def test_declared_length_and_streamed_cap() -> None:
    """A big Content-Length is refused up front, and a lying or missing one is caught streaming."""
    check_declared_length(None, 10)
    check_declared_length("not-a-number", 10)
    check_declared_length("10", 10)
    with pytest.raises(ResponseTooLarge) as declared:
        check_declared_length("11", 10)
    assert declared.value.declared == 11

    assert read_capped_body([b"abc", b"", b"def"], 6) == b"abcdef"
    with pytest.raises(ResponseTooLarge):
        read_capped_body([b"abc", b"defg"], 6)


# ---------------------------------------------------------------------------------------------
# URL vetting
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://lms.example.edu/config",  # plain http without allow_http
        "ftp://lms.example.edu/config",
        "file:///etc/passwd",
        "gopher://lms.example.edu/",
        "//lms.example.edu/config",
        "/config",
        "lms.example.edu/config",
        "https://",
        "https:///config",
        "https://user@lms.example.edu/config",
        "https://user:pw@lms.example.edu/config",
        "https://lms.example.edu@attacker.io/config",
        "https://lms.example.edu/config#frag",
        "https://lms.example.edu/config#",
        "https://lms.example.edu\\@attacker.io/config",
        "https://lms.example.edu/con fig",
        "https://lms.example.edu/config\r\nHost: attacker.io",
        "https://lms.example.edu:0/config",
        "https://evil.com;script-src*/config",
        "https://evil.com'/config",
        "https://-evil.com/config",
        "https://lms.example.edu:99999/config",
        "https://lms.example.edu:abc/config",
        "https://lms.example.edu/" + "a" * 3000,
        "",
    ],
)
def test_parse_target_refuses_unsafe_urls(url: str) -> None:
    """Scheme, fragment, userinfo, whitespace and port abuse are all refused before any lookup."""
    with pytest.raises(GuardError) as error:
        parse_target(url)
    assert error.value.reason == http_guard.REASON_URL


def test_parse_target_accepts_ip_literals_and_idna_hosts() -> None:
    """The host character allowlist still lets IP literals and punycoded names through."""
    assert parse_target("https://[2001:db8::1]/c").host == "2001:db8::1"
    assert parse_target("https://203.0.113.9/c").host == "203.0.113.9"
    assert parse_target("https://bücher.example/c").host == "xn--bcher-kva.example"


@pytest.mark.parametrize(
    "host",
    [
        "straße.example",
        "faß.edu",
        "βόλος.example",
        "ζνς.example",
        "Bücher.example",
        "İstanbul.example",
        "xn--strae-oqa.example",
        "my_lms.local",
        "lms.example.edu",
    ],
)
def test_every_parser_encodes_a_host_like_requests(host: str) -> None:
    """A secret keeps going to the host that requests would send it to, whatever the alphabet."""
    url = f"https://{host}/x"
    sent_to = urlsplit(str(requests.Request("GET", url).prepare().url)).hostname
    assert parse_target(url).host == sent_to
    assert urlsplit(normalize_site_url(url)).hostname == sent_to
    assert url_is_under_site(url, f"https://{sent_to}")
    assert url_is_under_site(f"https://{sent_to}/x", url)
    assert _parse_url_origin(url) == ("https", sent_to, 443)
    assert _safe_origin(url) == f"https://{sent_to}"


@pytest.mark.parametrize("host", ["a..example", "a" * 64 + ".example", "é_x.example", "-é.example"])
def test_hosts_that_cannot_be_encoded_are_refused(host: str) -> None:
    """A host with an empty, overlong or disallowed label has no DNS name."""
    with pytest.raises(GuardError) as error:
        parse_target(f"https://{host}/x")
    assert error.value.reason == http_guard.REASON_URL
    with pytest.raises(ValueError):
        normalize_site_url(f"https://{host}")
    assert not url_is_under_site(f"https://{host}/x", f"https://{host}")


def test_parse_target_allows_http_only_when_asked() -> None:
    """Plain http is a development-only affordance."""
    assert parse_target("http://localhost:8080/c", allow_http=True).scheme == "http"
    with pytest.raises(GuardError):
        parse_target("http://localhost:8080/c")


def test_parse_target_builds_host_header_and_origin() -> None:
    """The Host header drops a default port and brackets an IPv6 literal."""
    default = parse_target("https://LMS.example.edu/a/b?x=1&y=2")
    assert (default.host, default.port, default.path_and_query) == (
        "lms.example.edu",
        443,
        "/a/b?x=1&y=2",
    )
    assert default.host_header == "lms.example.edu"
    assert default.origin == "https://lms.example.edu"

    custom = parse_target("https://lms.example.edu:8443")
    assert custom.path_and_query == "/"
    assert custom.host_header == "lms.example.edu:8443"

    v6 = parse_target("https://[2001:db8::1]:9443/x")
    assert v6.host == "2001:db8::1"
    assert v6.host_header == "[2001:db8::1]:9443"


# ---------------------------------------------------------------------------------------------
# Address vetting
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        PUBLIC_V4,
        "2606:4700:4700::1111",
        "::ffff:8.8.8.8",  # IPv4-mapped public address
    ],
)
def test_public_addresses_are_accepted(address: str) -> None:
    """Routable unicast addresses pass."""
    assert is_public_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.255.255.254",
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # noqa: S104
        "224.0.0.1",
        "239.255.255.250",
        "240.0.0.1",
        "255.255.255.255",
        "198.51.100.7",  # documentation range
        "::1",
        "::",
        "fe80::1",
        "fe80::1%eth0",
        "fc00::1",
        "fd12:3456::1",
        "fec0::1",  # site-local
        "feff::1",
        "ff02::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "::127.0.0.1",  # IPv4-compatible
        "64:ff9b::7f00:1",  # NAT64 wrapping 127.0.0.1
        "2002:7f00:1::",  # 6to4 wrapping 127.0.0.1
        "2001:db8::1",  # documentation range
        "not-an-ip",
        "",
    ],
)
def test_non_public_addresses_are_refused(address: str) -> None:
    """Loopback, private, link-local, multicast, reserved and wrapped internal addresses fail."""
    assert not is_public_address(address)


def test_resolve_pinned_refuses_a_mixed_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """One internal address in the answer refuses the host, even when another is public."""
    _resolves_to(monkeypatch, PUBLIC_V4, "127.0.0.1")
    with pytest.raises(GuardError) as error:
        resolve_pinned(HOST, 443)
    assert error.value.reason == http_guard.REASON_HOST_REFUSED


def test_resolve_pinned_dedups_caps_and_can_allow_private(monkeypatch: pytest.MonkeyPatch) -> None:
    """Duplicates collapse, the list is capped, and the dev override admits loopback."""
    _resolves_to(monkeypatch, PUBLIC_V4, PUBLIC_V4, "8.8.8.8", "8.8.4.4", "1.1.1.1")
    assert resolve_pinned(HOST, 443) == [PUBLIC_V4, "8.8.8.8", "8.8.4.4"]

    _resolves_to(monkeypatch, "127.0.0.1")
    assert resolve_pinned(HOST, 443, allow_private=True) == ["127.0.0.1"]


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "169.254.0.1",
        "fe80::1",
        "febf::1",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "2002:a9fe:a9fe::",
    ],
)
def test_link_local_addresses_are_refused_even_when_private_ones_are_allowed(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """Cloud metadata services live there, so an internal URL never reaches them."""
    _resolves_to(monkeypatch, address)
    with pytest.raises(GuardError) as error:
        resolve_pinned(HOST, 80, allow_private=True)
    assert error.value.reason == http_guard.REASON_HOST_REFUSED

    # Beside a good address it is left out. The connection is pinned, so nothing can pick it later.
    _resolves_to(monkeypatch, address, "10.0.0.5", address)
    assert resolve_pinned(HOST, 80, allow_private=True) == ["10.0.0.5"]

    # A host that has to be public is still refused as a whole.
    _resolves_to(monkeypatch, PUBLIC_V4, address)
    with pytest.raises(GuardError) as error:
        resolve_pinned(HOST, 80)
    assert error.value.reason == http_guard.REASON_HOST_REFUSED


V6 = ["2606:4700::1", "2606:4700::2", "2606:4700::3"]
V4 = ["8.8.8.8", "8.8.4.4", "1.1.1.1"]


@pytest.mark.parametrize(
    ("answer", "pinned"),
    [
        ([*V6, V4[0]], [V6[0], V4[0], V6[1]]),
        ([*V4, V6[0]], [V4[0], V6[0], V4[1]]),
        ([V6[0], *V4], [V6[0], V4[0], V4[1]]),
        ([V6[0], V4[0]], [V6[0], V4[0]]),
        (V6, V6),
    ],
)
def test_the_second_attempt_goes_to_the_other_address_family(
    monkeypatch: pytest.MonkeyPatch, answer: list[str], pinned: list[str]
) -> None:
    """A server without working IPv6 still reaches a host that lists many IPv6 addresses."""
    _resolves_to(monkeypatch, *answer)
    assert resolve_pinned(HOST, 443) == pinned


def test_every_address_is_vetted_and_not_only_the_ones_that_are_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An internal address behind the cap refuses the host too."""
    _resolves_to(monkeypatch, *V4, *V6, "10.0.0.5")
    with pytest.raises(GuardError) as error:
        resolve_pinned(HOST, 443)
    assert error.value.reason == http_guard.REASON_HOST_REFUSED


def test_dead_ipv6_addresses_leave_time_for_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
    """One connect timeout may pass before the other family is tried, and no more."""
    _resolves_to(monkeypatch, *V6, V4[0])
    dialled: list[str] = []

    def pool(_target: Any, address: str, *_args: Any) -> mock.Mock:
        dialled.append(address)
        if ":" in address:
            return mock.Mock(urlopen=mock.Mock(side_effect=ConnectTimeoutError(None, "timed out")))
        answer = urllib3.HTTPResponse(io.BytesIO(b"{}"), status=200, preload_content=False)
        return mock.Mock(urlopen=mock.Mock(return_value=answer))

    monkeypatch.setattr(http_guard, "_connection_pool", pool)
    assert guarded_request("POST", f"https://{HOST}/scores", max_bytes=99).body == b"{}"
    assert dialled == [V6[0], V4[0]]


def test_gzip_answer_in_several_members_is_read_once(local_server: Callable[..., Any]) -> None:
    """A member as long as the read size once made urllib3 repeat data until memory ran out.

    LMS answers are read this way. Two members are enough to see it, and too few to use much memory
    if it ever comes back.
    """
    members = [letter * http_guard.STREAM_CHUNK_SIZE for letter in (b"a", b"b")]
    server = local_server()
    server.responder = lambda _req: StubResponse(
        200, b"".join(gzip.compress(member) for member in members), {"Content-Encoding": "gzip"}
    )
    with requests.get(f"http://127.0.0.1:{server.port}/", stream=True, timeout=5) as response:
        body = read_capped_body(response.iter_content(http_guard.STREAM_CHUNK_SIZE), 1 << 20)
    assert body == b"".join(members)


def test_gzip_body_in_several_members_is_decoded_once(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A member as long as the read size once made urllib3 repeat data until memory ran out.

    Two members are enough to see it, and too few to use much memory if it ever comes back.
    """
    members = [letter * http_guard.STREAM_CHUNK_SIZE for letter in (b"a", b"b")]
    server = local_server()
    server.responder = lambda _req: StubResponse(
        200, b"".join(gzip.compress(member) for member in members), {"Content-Encoding": "gzip"}
    )
    _resolves_to(monkeypatch, "127.0.0.1")
    response = _get(server, max_bytes=1 << 20, decode_content=True)
    assert response.body == b"".join(members)


@pytest.mark.parametrize("address", ["10.0.0.5", "fd12:3456::1", "fec0::1", "127.0.0.1", "::1"])
def test_other_private_addresses_are_accepted_when_allowed(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """The internal URL still reaches every ordinary private address."""
    _resolves_to(monkeypatch, address)
    assert resolve_pinned(HOST, 80, allow_private=True) == [address]


def test_resolve_pinned_reports_an_unresolvable_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lookup failure is its own reason, not a crash."""
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", mock.Mock(side_effect=socket.gaierror))
    with pytest.raises(GuardError) as error:
        resolve_pinned(HOST, 443)
    assert error.value.reason == http_guard.REASON_UNRESOLVABLE


# ---------------------------------------------------------------------------------------------
# Real connections
# ---------------------------------------------------------------------------------------------


def _json_ok(_request: RecordedRequest) -> StubResponse:
    return StubResponse(200, b'{"ok": true}', {"Content-Type": "application/json"})


def _get(server: Any, **kwargs: Any) -> http_guard.GuardedResponse:
    """GET /config on the named host, over http, with the development overrides on."""
    return guarded_request(
        "GET",
        f"http://{HOST}:{server.port}/config?a=1",
        max_bytes=kwargs.pop("max_bytes", 1024),
        allow_http=True,
        allow_private=True,
        **kwargs,
    )


def test_hostname_resolving_to_loopback_is_refused_without_connecting(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """The SSRF case: a public-looking name that resolves to 127.0.0.1 never gets a request."""
    server = local_server()
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        guarded_request(
            "GET", f"http://{HOST}:{server.port}/config", max_bytes=1024, allow_http=True
        )

    assert error.value.reason == http_guard.REASON_HOST_REFUSED
    assert server.requests == []


def test_request_connects_to_the_resolved_address_with_the_original_host_header(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """The name resolves to loopback (dev override), and the server sees Host: <name>:<port>."""
    server = local_server()
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")

    response = _get(server)

    assert response.status_code == 200
    assert response.body == b'{"ok": true}'
    [seen] = server.requests
    assert (seen.method, seen.path) == ("GET", "/config?a=1")
    assert seen.headers["host"] == f"{HOST}:{server.port}"
    assert seen.headers["accept-encoding"] == "identity"
    assert "authorization" not in seen.headers


def test_dns_rebinding_cannot_change_where_the_connection_goes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The host is resolved once. A second, hostile answer is never asked for or dialled."""
    answers = iter([[PUBLIC_V4], ["127.0.0.1"], ["127.0.0.1"]])

    def rebinding(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in next(answers)]

    resolver = mock.Mock(side_effect=rebinding)
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", resolver)
    dialled: list[tuple[str, int]] = []

    def refuse_to_connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> None:
        dialled.append(address)
        raise OSError("no route in tests")

    monkeypatch.setattr("urllib3.util.connection.create_connection", refuse_to_connect)

    with pytest.raises(GuardError) as error:
        guarded_request("GET", f"https://{HOST}/config", max_bytes=1024)

    assert error.value.reason == http_guard.REASON_TRANSPORT
    assert resolver.call_count == 1
    assert dialled == [(PUBLIC_V4, 443)]  # the pinned address, never the name or loopback


def test_each_vetted_address_is_tried_in_order_when_connecting_fails(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A dual-stack host whose first address is unreachable still works, on a vetted address."""
    server = local_server()
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.2", "127.0.0.1")  # nothing listens on 127.0.0.2:<port>
    real_connect = http_guard.urllib3.util.connection.create_connection
    dialled: list[str] = []

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> Any:
        dialled.append(address[0])
        if address[0] == "127.0.0.2":
            raise ConnectionRefusedError
        return real_connect(address, *args, **kwargs)

    monkeypatch.setattr("urllib3.util.connection.create_connection", connect)

    assert _get(server).status_code == 200
    assert dialled == ["127.0.0.2", "127.0.0.1"]


def test_redirects_are_never_followed(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A 302 is refused, and the redirect target is never requested."""
    server = local_server()
    server.responder = lambda _req: StubResponse(
        302, headers={"Location": f"http://{HOST}:{server.port}/elsewhere"}
    )
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        _get(server)

    assert error.value.reason == http_guard.REASON_REDIRECT
    assert [request.path for request in server.requests] == ["/config?a=1"]


def test_declared_oversize_body_is_refused(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A Content-Length over the cap is refused before the body is read."""
    server = local_server()
    server.responder = lambda _req: StubResponse(200, b"x" * 2048)
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        _get(server, max_bytes=1024)

    assert error.value.reason == http_guard.REASON_TOO_LARGE


def test_undeclared_oversize_stream_is_aborted(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A body with no Content-Length is cut off at the cap, not read to the end."""
    server = local_server()
    server.responder = lambda _req: StubResponse(200, chunks=[b"x" * 65536] * 64)
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        _get(server, max_bytes=100_000)

    assert error.value.reason == http_guard.REASON_TOO_LARGE


def test_error_status_with_a_huge_body_is_returned_with_an_empty_body(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """The caller sees the status of an error reply, never an oversize upstream body."""
    server = local_server()
    server.responder = lambda _req: StubResponse(400, b"e" * 5000)
    _resolves_to(monkeypatch, "127.0.0.1")

    response = _get(server, max_bytes=1024)

    assert (response.status_code, response.body) == (400, b"")


def test_encoded_bodies_are_refused(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """Identity encoding is requested, so a compressed reply (a bomb vector) is refused."""
    server = local_server()
    server.responder = lambda _req: StubResponse(200, b"\x1f\x8b", {"Content-Encoding": "gzip"})
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        _get(server)

    assert error.value.reason == http_guard.REASON_ENCODING


def test_a_slow_reply_hits_the_read_timeout(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """A server that stalls is cut off by the read timeout."""
    server = local_server()
    server.responder = lambda _req: StubResponse(200, b"{}", delay=1.5)
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as error:
        _get(server, timeout=(1.0, 0.3))

    assert error.value.reason == http_guard.REASON_TRANSPORT


def test_total_deadline_overrides_module_default_and_preserves_monkeypatch(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """Explicit total_deadline caps slow responses; None still honors TOTAL_DEADLINE_SECONDS."""
    server = local_server()
    server.responder = lambda _req: StubResponse(200, b"{}", delay=0.25)
    _resolves_to(monkeypatch, "127.0.0.1")

    with pytest.raises(GuardError) as explicit_error:
        _get(server, timeout=(1.0, 2.0), total_deadline=0.1)
    assert explicit_error.value.reason == http_guard.REASON_TRANSPORT

    monkeypatch.setattr(http_guard, "TOTAL_DEADLINE_SECONDS", 0.1)
    with pytest.raises(GuardError) as default_error:
        _get(server, timeout=(1.0, 2.0))
    assert default_error.value.reason == http_guard.REASON_TRANSPORT


def _drip_one_connection(listener: socket.socket, mode: str, cert: str, key: str) -> None:
    """Answer one request by sending a byte every half second, as a hostile receiver would.

    Args:
        listener: Listening socket that accepts the single connection.
        mode: ``"headers"`` drips the header block and ``"body"`` drips a 20-byte body after a
            complete header block. ``"tls-headers"`` and ``"tls-body"`` do the same inside a TLS
            session that the server completes first, so each byte travels in its own record.
            ``"tls-handshake"`` drips the server's side of the handshake instead.
        cert: Certificate for the TLS modes.
        key: Private key for the TLS modes.
    """
    try:
        raw, _ = listener.accept()
    except OSError:
        return
    conn: socket.socket = raw
    try:
        if mode == "tls-handshake":
            # A handshake record that announces 16 KiB, then the rest one byte at a time.
            conn.recv(65536)
            conn.sendall(b"\x16\x03\x03\x40\x00")
            for _ in range(16):
                time.sleep(0.5)
                conn.sendall(b"x")
            return
        if mode.startswith("tls-"):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            conn = context.wrap_socket(raw, server_side=True)
        conn.recv(65536)
        if mode.endswith("headers"):
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            for _ in range(16):
                time.sleep(0.5)
                conn.sendall(b"X")
            conn.sendall(b": y\r\nContent-Length: 0\r\n\r\n")
        else:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n")
            for _ in range(20):
                time.sleep(0.5)
                conn.sendall(b"a")
    except OSError:
        return
    finally:
        conn.close()


@pytest.fixture
def trickling_server() -> Iterator[Callable[[str, str, str], int]]:
    """Start a local receiver that drips bytes on its one connection, and return its port."""
    listeners: list[socket.socket] = []

    def start(mode: str, cert: str, key: str) -> int:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listeners.append(listener)
        threading.Thread(
            target=_drip_one_connection, args=(listener, mode, cert, key), daemon=True
        ).start()
        port: int = listener.getsockname()[1]
        return port

    yield start
    for listener in listeners:
        listener.close()


@pytest.mark.parametrize("mode", ["headers", "body", "tls-handshake", "tls-headers", "tls-body"])
def test_total_deadline_bounds_a_receiver_that_drips_bytes(
    monkeypatch: pytest.MonkeyPatch,
    trickling_server: Callable[[str, str, str], int],
    self_signed_cert: Callable[..., tuple[str, str]],
    mode: str,
) -> None:
    """A receiver that keeps every read inside the read timeout still runs out the total deadline.

    The server takes about eight seconds. With a one-second deadline the call must give up
    around one second, whether the trickle is in the headers or the body, plain or over TLS.
    """
    cert, key = self_signed_cert(HOST)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)
    port = trickling_server(mode, cert, key)
    _resolves_to(monkeypatch, "127.0.0.1")
    scheme = "https" if mode.startswith("tls-") else "http"

    started = time.monotonic()
    try:
        guarded_request(
            "POST",
            f"{scheme}://{HOST}:{port}/hook",
            max_bytes=1024,
            body=b"{}",
            allow_http=True,
            allow_private=True,
            timeout=(1.0, 1.0),
            total_deadline=1.0,
        )
        outcome = "returned"
    except GuardError as error:
        outcome = error.reason
    elapsed = time.monotonic() - started

    assert elapsed < 2.5, f"call ran {elapsed:.2f}s against a 1.0s deadline ({outcome})"
    assert outcome == http_guard.REASON_TRANSPORT


def test_post_sends_the_body_and_only_the_headers_it_was_given(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """The guard adds no credentials of its own, and the caller's Authorization is forwarded."""
    server = local_server()
    server.responder = lambda _req: StubResponse(201, b'{"client_id": "c"}')
    _resolves_to(monkeypatch, "127.0.0.1")
    url = f"http://{HOST}:{server.port}/register"
    kwargs: dict[str, Any] = {"max_bytes": 1024, "allow_http": True, "allow_private": True}

    guarded_request(
        "POST", url, body=b'{"a": 1}', headers={"Content-Type": "application/json"}, **kwargs
    )
    guarded_request("POST", url, body=b"{}", headers={"Authorization": "Bearer t0k"}, **kwargs)

    first, second = server.requests
    assert first.body == b'{"a": 1}'
    assert first.headers["content-type"] == "application/json"
    assert "authorization" not in first.headers
    assert second.headers["authorization"] == "Bearer t0k"


@pytest.mark.parametrize(
    "credential", ["s3cret-0042\n", "s3cret-0042\r\nX: y", "s3cret-0042\u201d"]
)
def test_a_header_that_cannot_be_sent_is_refused_without_its_text(
    local_server: Callable[..., Any], credential: str
) -> None:
    """A credential with a line break or a stray character never reaches the error text."""
    server = local_server()
    with pytest.raises(GuardError) as error:
        guarded_request(
            "GET",
            f"http://127.0.0.1:{server.port}/x",
            max_bytes=100,
            headers={"Authorization": f"JWT {credential}"},
            allow_http=True,
            allow_private=True,
        )
    assert error.value.reason == http_guard.REASON_HEADER
    assert "s3cret" not in "".join(traceback.format_exception(error.value))
    assert server.requests == []


def test_proxy_environment_is_ignored(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """An HTTP(S)_PROXY in the environment cannot reroute the request."""
    server = local_server()
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")

    assert _get(server).status_code == 200
    assert len(server.requests) == 1


# ---------------------------------------------------------------------------------------------
# TLS: pinning the address must not weaken certificate or host-name checks
# ---------------------------------------------------------------------------------------------


def _https_get(server: Any) -> http_guard.GuardedResponse:
    return guarded_request(
        "GET", f"https://{HOST}:{server.port}/config", max_bytes=1024, allow_private=True
    )


def test_tls_checks_the_certificate_against_the_original_host_name(
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., Any],
    self_signed_cert: Callable[..., tuple[str, str]],
) -> None:
    """Connecting to an IP still sends the name as SNI and verifies the certificate against it."""
    cert, key = self_signed_cert(HOST)
    server = local_server((cert, key))
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)

    assert _https_get(server).status_code == 200
    assert server.server_names == [HOST]
    assert server.requests[0].headers["host"] == f"{HOST}:{server.port}"


def test_tls_refuses_a_certificate_for_another_host_name(
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., Any],
    self_signed_cert: Callable[..., tuple[str, str]],
) -> None:
    """A trusted certificate for a different name is a failure, not a pass-through."""
    cert, key = self_signed_cert("other.example.test")
    server = local_server((cert, key))
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)

    with pytest.raises(GuardError) as error:
        _https_get(server)

    assert error.value.reason == http_guard.REASON_TRANSPORT
    assert server.requests == []


def test_tls_refuses_an_untrusted_certificate(
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., Any],
    self_signed_cert: Callable[..., tuple[str, str]],
) -> None:
    """A self-signed certificate that is not in the trust store is refused."""
    cert, key = self_signed_cert(HOST)
    server = local_server((cert, key))
    server.responder = _json_ok
    _resolves_to(monkeypatch, "127.0.0.1")
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)

    with pytest.raises(GuardError) as error:
        _https_get(server)

    assert error.value.reason == http_guard.REASON_TRANSPORT
    assert server.requests == []


def test_repeated_response_headers_are_folded_with_comma_space(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """Repeated response headers like Link rel=next/prev are folded in order, not overwritten."""
    server = local_server()
    server.responder = lambda _req: StubResponse(
        200,
        b"[]",
        headers=[
            ("Content-Type", "application/json"),
            ("Link", '<https://lms.example.test/members?page=2>; rel="next"'),
            ("Link", '<https://lms.example.test/members?page=0>; rel="prev"'),
        ],
    )
    _resolves_to(monkeypatch, "127.0.0.1")

    response = _get(server)

    assert response.status_code == 200
    assert response.headers["link"] == (
        '<https://lms.example.test/members?page=2>; rel="next", '
        '<https://lms.example.test/members?page=0>; rel="prev"'
    )
