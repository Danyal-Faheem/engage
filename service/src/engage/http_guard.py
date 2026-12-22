"""Shared guards for outbound HTTP: origin comparison, body caps, timeouts, and an SSRF guard.

The LMS connector client and LTI Dynamic Registration both talk to a remote LMS, and both
must bound what a remote server can make Engage read. The pieces they have in common live here so
there is one implementation of each guard.

``guarded_request`` is for connector requests and for URLs that a remote party chose, such as the
``openid_configuration`` URL a platform hands to Dynamic Registration. It refuses non-public
addresses unless the caller allows them (``egress_policy_for`` decides), resolves the host
once and connects to that address (so a second DNS answer cannot redirect the connection), never
follows redirects, and bounds the time and size of the response. It is deliberately not built on
``requests``: that library reads proxy settings, ``.netrc`` credentials and CA bundles from the
environment, any of which can undo a connection guard.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import certifi
import idna
import urllib3
from django.conf import settings
from urllib3 import exceptions as urllib3_exceptions
from urllib3.connection import HTTPConnection, HTTPSConnection

DEFAULT_CONNECT_TIMEOUT = 3.0
DEFAULT_READ_TIMEOUT = 10.0
# A slow server can keep every individual read inside the read timeout and still drip for ever.
TOTAL_DEADLINE_SECONDS = 20.0
STREAM_CHUNK_SIZE = 8192
# urllib3 rejects a timeout of zero, so a deadline that is about to pass is given this much.
_MIN_TOTAL_SECONDS = 0.001
MAX_URL_LENGTH = 2048
MAX_PINNED_ADDRESSES = 3
_DEFAULT_PORTS = {"http": 80, "https": 443}

# Reasons a guarded request can fail. They are stable and safe to log.
REASON_URL = "url"
REASON_HOST_REFUSED = "host_refused"
REASON_UNRESOLVABLE = "unresolvable"
REASON_TRANSPORT = "transport"
REASON_REDIRECT = "redirect"
REASON_TOO_LARGE = "too_large"
REASON_ENCODING = "encoding"
REASON_HEADER = "header"


class ResponseTooLarge(Exception):  # noqa: N818
    """Raised when a response body is, or declares itself to be, over the size cap."""

    def __init__(self, max_bytes: int, *, declared: int | None = None) -> None:
        """Initialize the error.

        Args:
            max_bytes: The cap that was exceeded.
            declared: The length announced by Content-Length, when that is what tripped the cap.
        """
        super().__init__(f"Response exceeds {max_bytes} bytes")
        self.max_bytes = max_bytes
        self.declared = declared


def origin_of(url: str) -> tuple[str, str, int | None]:
    """Return the (scheme, host, port) origin of an absolute URL, with default ports filled in.

    Components are parsed, never compared as string prefixes, so ``https://lms.example.edu`` and
    ``https://lms.example.edu.attacker.io`` are different origins.

    Args:
        url: Absolute http or https URL.

    Returns:
        Lower-cased scheme and host, and the explicit or default port.

    Raises:
        ValueError: If the URL has an invalid port.
    """
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def ascii_host(hostname: str) -> str:
    """Encode a host name for DNS, the way ``requests`` does.

    Every parser in this project uses this one function, so that two of them never read one URL as
    two hosts. The codec built into Python follows an older standard and sends ``straße.example``
    to ``strasse.example``, which is another domain. It is still right for names that are ASCII
    already, where it only checks the length of each label.

    Args:
        hostname: Host name or IP literal without brackets.

    Returns:
        The lower-case ASCII form.

    Raises:
        UnicodeError: If the name has an empty, overlong or disallowed label.
    """
    encoded = hostname.encode("idna") if hostname.isascii() else idna.encode(hostname, uts46=True)
    return encoded.decode("ascii").lower()


def normalize_site_url(url: str) -> str:
    """Canonicalize an LMS site base URL and reject malformed or unsafe inputs.

    Args:
        url: Candidate http or https site URL.

    Returns:
        Canonical URL with lower-cased scheme and IDNA-ASCII host, bracketed IPv6 literal when
        applicable, default ports omitted, and trailing path slashes stripped.

    Raises:
        ValueError: If the URL is not a valid http or https site URL without userinfo, query
            parameters, fragments, whitespace, control characters, or backslashes.
    """
    if (
        not isinstance(url, str)
        or not url
        or any(
            ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char in {"\\", "#", "?"}
            for char in url
        )
    ):
        raise ValueError("Invalid site URL.")
    parts = urllib.parse.urlsplit(url)
    port = parts.port
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise ValueError("Site URL must use http or https.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("Site URL must not contain userinfo.")
    if not parts.hostname or port == 0:
        raise ValueError("Site URL must include a valid host and non-zero port.")
    if parts.query or parts.fragment:
        raise ValueError("Site URL must not contain a query or fragment.")
    if any(seg == ".." for seg in urllib.parse.unquote(parts.path).split("/")):
        raise ValueError("Site URL must not contain path traversal.")
    try:
        host = ascii_host(parts.hostname)
    except UnicodeError as exc:
        raise ValueError("Site URL contains an invalid hostname.") from exc
    formatted_host = f"[{host}]" if ":" in host else host
    if port is None or port == _DEFAULT_PORTS[scheme]:
        host_port = formatted_host
    else:
        host_port = f"{formatted_host}:{port}"
    path = parts.path.rstrip("/")
    return f"{scheme}://{host_port}{path}"


def url_is_under_site(url: str, site_url: str) -> bool:
    """Check whether a URL matches a site's origin and resides under its path prefix.

    Args:
        url: Candidate URL to check.
        site_url: Configured site base URL (root or subdirectory deployment).

    Returns:
        True when ``url`` is a valid http/https URL matching ``site_url``'s origin and residing
        at or beneath ``site_url``'s path prefix; False otherwise.
    """
    if (
        not isinstance(url, str)
        or not url
        or any(
            ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char == "\\" for char in url
        )
    ):
        return False
    try:
        normalized_site = normalize_site_url(site_url)
        url_parts = urllib.parse.urlsplit(url)
        url_port = url_parts.port
        url_scheme = url_parts.scheme.lower()
        if url_scheme not in _DEFAULT_PORTS:
            return False
        if (
            url_parts.username is not None
            or url_parts.password is not None
            or "@" in url_parts.netloc
        ):
            return False
        if not url_parts.hostname or url_port == 0:
            return False
        url_host = ascii_host(url_parts.hostname)
        url_origin = (url_scheme, url_host, url_port or _DEFAULT_PORTS[url_scheme])
        if url_origin != origin_of(normalized_site):
            return False
    except ValueError:
        return False

    site_path = urllib.parse.urlsplit(normalized_site).path
    url_path = url_parts.path
    if any(seg == ".." for seg in urllib.parse.unquote(url_path).split("/")):
        return False
    if site_path == "":
        return True
    return url_path == site_path or url_path.startswith(site_path + "/")


@dataclass(frozen=True)
class EgressPolicy:
    """Which addresses and schemes one outbound request may use."""

    allow_private: bool
    allow_http: bool


def egress_policy_for(
    url: str, *, internal_base_url: str = "", http_base_url: str = ""
) -> EgressPolicy:
    """Decide which addresses and schemes a request to one URL may use.

    A URL must be https and have a public address, unless staff configured the site it is under.
    The site is compared by origin and path, so a look-alike host gets the strict rules. Pass
    the exact URL that will be requested, and pass only sites that staff typed, never one that a
    remote party sent.

    Args:
        url: The absolute URL that will be requested.
        internal_base_url: Site that Engage reaches on its own network. URLs under it may have a
            private address and may use plain http.
        http_base_url: Site that may use plain http. Its address must still be public.

    Returns:
        The policy for this URL. Under DEBUG plain http is always allowed, and private addresses
        too when ENGAGE_DR_ALLOW_PRIVATE_HOSTS is set.
    """
    internal = url_is_under_site(url, internal_base_url)
    debug = bool(settings.DEBUG)
    return EgressPolicy(
        allow_private=internal
        or (debug and bool(getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False))),
        allow_http=internal or debug or url_is_under_site(url, http_base_url),
    )


def check_declared_length(content_length: str | None, max_bytes: int) -> None:
    """Refuse a response whose Content-Length announces a body over the cap.

    A missing or unparseable header is not an error here. The streaming read enforces the cap
    for bodies that lie about, or omit, their length.

    Args:
        content_length: Raw Content-Length header value, if any.
        max_bytes: Maximum number of body bytes allowed.

    Raises:
        ResponseTooLarge: If the declared length is over max_bytes.
    """
    if content_length is None:
        return
    try:
        declared = int(content_length)
    except ValueError:
        return
    if declared > max_bytes:
        raise ResponseTooLarge(max_bytes, declared=declared)


def read_capped_body(chunks: Iterable[bytes], max_bytes: int) -> bytes:
    """Collect streamed body chunks, aborting as soon as the total passes the cap.

    The caller closes the connection when this raises, so the rest of an oversized body is never
    read.

    Args:
        chunks: Body chunks, in order.
        max_bytes: Maximum number of body bytes allowed.

    Returns:
        The whole body.

    Raises:
        ResponseTooLarge: If the body is longer than max_bytes.
    """
    body = bytearray()
    for chunk in chunks:
        if chunk:
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ResponseTooLarge(max_bytes)
    return bytes(body)


class GuardError(Exception):
    """A guarded request was refused or failed. The message is a stable reason, never a URL."""

    def __init__(self, reason: str, *, status_code: int | None = None) -> None:
        """Initialize the error.

        Args:
            reason: One of the REASON_* constants.
            status_code: The HTTP status, when the server answered with one that was refused.
        """
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True)
class Target:
    """A parsed, vetted request target."""

    scheme: str
    host: str  # lower-case ASCII, IPv6 without brackets
    port: int
    path_and_query: str

    @property
    def host_header(self) -> str:
        """Return the Host header value, with the port only when it is not the default.

        Returns:
            The value to send as ``Host``.
        """
        host = f"[{self.host}]" if ":" in self.host else self.host
        if self.port == _DEFAULT_PORTS[self.scheme]:
            return host
        return f"{host}:{self.port}"

    @property
    def origin(self) -> str:
        """Return the origin (scheme, host and non-default port) of the target.

        Returns:
            For example ``https://lms.example.edu``, usable in a CSP source list.
        """
        return f"{self.scheme}://{self.host_header}"


_HOST_PATTERN = re.compile(r"[a-z0-9]([a-z0-9._-]*[a-z0-9])?")


def _is_ip_literal(host: str) -> bool:
    """Return whether the host is an IPv4 or IPv6 literal.

    Args:
        host: Lower-cased host name without brackets.

    Returns:
        True when the host parses as an IP address.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def parse_target(url: str, *, allow_http: bool = False) -> Target:
    """Vet and parse an absolute URL supplied by a remote party.

    The scheme must be https (http only when allow_http), and the URL must carry no fragment and
    no userinfo. Nothing about the URL is resolved or fetched here.

    Args:
        url: The URL to vet.
        allow_http: Whether plain http is acceptable. Take it from ``egress_policy_for`` or a
            DEBUG check.

    Returns:
        The parsed target.

    Raises:
        GuardError: With REASON_URL if the URL is not acceptable.
    """
    if (
        not isinstance(url, str)
        or not url
        or len(url) > MAX_URL_LENGTH
        or any(ord(char) <= 0x20 or ord(char) == 0x7F or char == "\\" for char in url)
    ):
        raise GuardError(REASON_URL)
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise GuardError(REASON_URL) from None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or (scheme == "http" and not allow_http):
        raise GuardError(REASON_URL)
    if "#" in url or parts.fragment or "@" in parts.netloc or not parts.hostname or port == 0:
        raise GuardError(REASON_URL)
    try:
        host = ascii_host(parts.hostname)
    except UnicodeError:
        raise GuardError(REASON_URL) from None
    if not _HOST_PATTERN.fullmatch(host) and not _is_ip_literal(host):
        # Reject CSP- and header-significant characters (";", "'", "*", ...) in the host.
        raise GuardError(REASON_URL)
    path_and_query = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(scheme, host, port or _DEFAULT_PORTS[scheme], path_and_query)


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the IPv4 address an IPv6 address carries, for the transition formats that carry one.

    Args:
        ip: An IPv6 address.

    Returns:
        The embedded IPv4 address for IPv4-mapped, 6to4 and NAT64 (64:ff9b::/96) addresses,
        otherwise None.
    """
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in ipaddress.ip_network("64:ff9b::/96"):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def _parse_address(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP address and unwrap the IPv4 address that an IPv6 one may carry.

    Args:
        address: Textual IPv4 or IPv6 address. An IPv6 zone suffix (``%eth0``) is ignored.

    Returns:
        The address that a connection would reach, or None if the text is not an address.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        return _embedded_ipv4(ip) or ip
    return ip


def _is_link_local(address: str) -> bool:
    """Say whether an address is link-local, which is where cloud metadata services live.

    Args:
        address: Textual IPv4 or IPv6 address.

    Returns:
        True for 169.254.0.0/16 and fe80::/10, also when an IPv6 address wraps one.
    """
    ip = _parse_address(address)
    return ip is not None and ip.is_link_local


def is_public_address(address: str) -> bool:
    """Decide whether an IP address is a routable public unicast address.

    Loopback, private, link-local, site-local, multicast, unspecified, reserved, carrier-grade
    NAT and documentation ranges are all refused, and so is an IPv6 address that wraps one of
    those IPv4 addresses (``::ffff:127.0.0.1``, 6to4, NAT64).

    Args:
        address: Textual IPv4 or IPv6 address. An IPv6 zone suffix (``%eth0``) is ignored.

    Returns:
        True only if the address is public.
    """
    ip = _parse_address(address)
    if ip is None or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local):
        return False
    return bool(
        ip.is_global
        and not (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or ip.is_reserved
        )
    )


def resolve_pinned(host: str, port: int, *, allow_private: bool = False) -> list[str]:
    """Resolve a host once and vet every address it resolved to.

    Every answer must be public. A host with one public and one internal address is refused, not
    filtered, because a caller that picks an address later could be steered to the internal one.
    A link-local address is never returned, whatever the caller allows: no LMS has one, and cloud
    servers hand out credentials there. With allow_private it is left out when the host also has
    another address, because the connection goes to a returned address and nowhere else.

    Args:
        host: Host name or IP literal from parse_target.
        port: Port, used only to shape the lookup.
        allow_private: Also accept loopback and private addresses. Take it from
            ``egress_policy_for`` or a DEBUG check.

    Returns:
        The vetted addresses, de-duplicated and capped. They are in resolver order, except that
        the second one is of the other address family if the host has one. A server without
        working IPv6 then still reaches a host that lists many IPv6 addresses.

    Raises:
        GuardError: With REASON_UNRESOLVABLE if the host does not resolve, or REASON_HOST_REFUSED
            if any address is not allowed, or none is left.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise GuardError(REASON_UNRESOLVABLE) from None
    addresses: list[str] = []
    for family, _, _, _, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        address = str(sockaddr[0]).split("%", 1)[0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise GuardError(REASON_UNRESOLVABLE)
    if allow_private:
        addresses = [address for address in addresses if not _is_link_local(address)]
    elif not all(is_public_address(address) for address in addresses):
        raise GuardError(REASON_HOST_REFUSED)
    if not addresses:
        raise GuardError(REASON_HOST_REFUSED)
    is_ipv6 = ":" in addresses[0]
    other_family = next((address for address in addresses if (":" in address) != is_ipv6), None)
    if other_family is not None:
        addresses.remove(other_family)
        addresses.insert(1, other_family)
    return addresses[:MAX_PINNED_ADDRESSES]


@dataclass(frozen=True)
class GuardedResponse:
    """The vetted result of a guarded request."""

    status_code: int
    body: bytes
    headers: Mapping[str, str]


def _ca_bundle() -> str:
    """Return the CA bundle used to verify remote servers.

    The same variables ``requests`` honours, so an institution whose LMS uses a private CA
    configures it once for connectors and Dynamic Registration alike.

    Returns:
        Path to a CA bundle file or directory.
    """
    return (
        os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or certifi.where()
    )


def _shutdown(sock: socket.socket) -> None:
    """Shut a socket down in both directions, ignoring one that is already closed.

    The base class method is called on purpose. An SSLSocket's own shutdown clears its TLS state,
    which would race with the thread that is reading from it.

    Args:
        sock: The socket to shut down.
    """
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        return


class _Deadline:
    """Wall-clock deadline for one guarded request, enforced by shutting its sockets down.

    A socket timeout applies to each recv, so a receiver that sends one byte at a time never
    trips it. When the deadline passes, a timer shuts down every socket the request has
    connected, which unblocks whichever read is waiting. A socket connected after the deadline
    is shut down as soon as it is registered.
    """

    def __init__(self, seconds: float) -> None:
        """Set the deadline, counted from now.

        Args:
            seconds: Seconds from now until the deadline.
        """
        self._at = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._fired = False
        self._timer = threading.Timer(max(seconds, 0.0), self._fire)
        self._timer.daemon = True

    def arm(self) -> None:
        """Start the timer that enforces the deadline."""
        self._timer.start()

    def disarm(self) -> None:
        """Stop the timer once the request has finished."""
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        """Say whether the deadline has passed.

        Returns:
            True once the timer has fired or the time is up.
        """
        return self._fired or time.monotonic() >= self._at

    def remaining(self) -> float:
        """Return the time left before the deadline.

        Returns:
            Seconds left, never negative.
        """
        return max(self._at - time.monotonic(), 0.0)

    def watch(self, sock: socket.socket) -> None:
        """Register a connected socket, so that the deadline can shut it down.

        Args:
            sock: The socket of a connection made for this request.
        """
        with self._lock:
            if not self._fired:
                self._sockets.append(sock)
                return
        _shutdown(sock)

    def _fire(self) -> None:
        """Shut down every registered socket. Runs on the timer thread."""
        with self._lock:
            self._fired = True
            sockets = list(self._sockets)
        for sock in sockets:
            _shutdown(sock)


class _DeadlineHTTPConnection(HTTPConnection):
    """A plain connection that hands its socket to the request's deadline once connected."""

    def __init__(self, *args: Any, deadline: _Deadline | None = None, **kwargs: Any) -> None:
        """Keep the deadline that the socket is registered with.

        Args:
            *args: Positional arguments for HTTPConnection.
            deadline: The request's deadline, or None for no watching.
            **kwargs: Keyword arguments for HTTPConnection.
        """
        super().__init__(*args, **kwargs)
        self._deadline = deadline

    def connect(self) -> None:
        """Connect as usual, then register the socket with the deadline."""
        super().connect()
        if self._deadline is not None and self.sock is not None:
            self._deadline.watch(self.sock)


class _DeadlineHTTPSConnection(HTTPSConnection):
    """A TLS connection that hands its socket to the request's deadline once connected."""

    def __init__(self, *args: Any, deadline: _Deadline | None = None, **kwargs: Any) -> None:
        """Keep the deadline that the socket is registered with.

        Args:
            *args: Positional arguments for HTTPSConnection.
            deadline: The request's deadline, or None for no watching.
            **kwargs: Keyword arguments for HTTPSConnection.
        """
        super().__init__(*args, **kwargs)
        self._deadline = deadline

    def connect(self) -> None:
        """Connect and complete the TLS handshake, then register the socket with the deadline."""
        super().connect()
        if self._deadline is not None and self.sock is not None:
            self._deadline.watch(self.sock)


class _DeadlineHTTPPool(urllib3.HTTPConnectionPool):
    """A pool whose plain connections are watched by the request's deadline."""

    ConnectionCls = _DeadlineHTTPConnection


class _DeadlineHTTPSPool(urllib3.HTTPSConnectionPool):
    """A pool whose TLS connections are watched by the request's deadline."""

    ConnectionCls = _DeadlineHTTPSConnection


def _connection_pool(
    target: Target, address: str, timeout: urllib3.Timeout, deadline: _Deadline
) -> urllib3.HTTPConnectionPool:
    """Build a one-connection pool that dials a vetted address for a named host.

    Args:
        target: The vetted request target.
        address: The vetted IP address to connect to.
        timeout: Connect, read and total timeouts.
        deadline: The request's deadline, which shuts the connection down when it passes.

    Returns:
        A pool that connects to the address. For https, the certificate is checked against the
        original host name, and that name is sent as the SNI server name.
    """
    if target.scheme == "https":
        ca_bundle = _ca_bundle()
        is_directory = os.path.isdir(ca_bundle)
        return _DeadlineHTTPSPool(
            address,
            target.port,
            timeout=timeout,
            retries=False,
            cert_reqs="CERT_REQUIRED",
            ca_certs=None if is_directory else ca_bundle,
            ca_cert_dir=ca_bundle if is_directory else None,
            assert_hostname=target.host,
            server_hostname=target.host,
            ssl_minimum_version=ssl.TLSVersion.TLSv1_2,
            deadline=deadline,
        )
    return _DeadlineHTTPPool(
        address, target.port, timeout=timeout, retries=False, deadline=deadline
    )


def _is_connect_failure(error: BaseException) -> bool:
    """Tell a failure to reach an address apart from one after the connection was made.

    Args:
        error: Exception raised by urllib3.

    Returns:
        True if the next address is worth trying.
    """
    reason = getattr(error, "reason", None)
    connect_errors = (
        urllib3_exceptions.NewConnectionError,
        urllib3_exceptions.ConnectTimeoutError,
    )
    return isinstance(error, connect_errors) or isinstance(reason, connect_errors)


def guarded_request(
    method: str,
    url: str,
    *,
    max_bytes: int,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    allow_http: bool = False,
    allow_private: bool = False,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    total_deadline: float | None = None,
    decode_content: bool = False,
) -> GuardedResponse:
    """Send one HTTP request to a URL a remote party supplied, without trusting it.

    The URL is vetted, the host is resolved exactly once, every resulting address must be public
    (unless allow_private), and the connection goes to a resolved address with the original host
    name in Host and SNI, so a later DNS answer cannot change where the request lands. Redirects
    are never followed, the environment (proxies, .netrc) is never consulted, and the body is
    read in chunks and aborted at max_bytes. A status of 400 or above is returned to the caller,
    not raised.

    Args:
        method: HTTP method.
        url: Absolute URL to request.
        max_bytes: Maximum response body size.
        headers: Extra request headers. Host is always set from the URL.
        body: Optional request body.
        allow_http: Accept plain http. Take it from ``egress_policy_for`` or a DEBUG check.
        allow_private: Accept loopback and private addresses. Take it from
            ``egress_policy_for`` or a DEBUG check.
        timeout: (connect, read) timeouts in seconds.
        total_deadline: Overall deadline in seconds for connecting, sending and reading. Defaults
            to ``TOTAL_DEADLINE_SECONDS`` when ``None``. It is enforced by shutting the connection
            down, so a receiver that drips bytes cannot hold the call. The DNS lookup comes first
            and is not included. Only the system resolver limits how long that takes.
        decode_content: Decompress a body that the server compressed although it was asked not to,
            instead of refusing it. max_bytes then counts the decompressed bytes.

    Returns:
        The status, headers and bounded body. The body of an error status that is over
        max_bytes is returned empty.

    Raises:
        GuardError: If the URL or address is refused, a header cannot be sent, the host cannot be
            reached, the server answers with a redirect or an encoded body, or a successful body
            is over max_bytes.
    """
    target = parse_target(url, allow_http=allow_http)
    addresses = resolve_pinned(target.host, target.port, allow_private=allow_private)
    request_headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "Engage-LTI-Registration",
        **(headers or {}),
        "Host": target.host_header,
    }
    deadline = _Deadline(TOTAL_DEADLINE_SECONDS if total_deadline is None else total_deadline)
    deadline.arm()
    last_error: BaseException | None = None
    try:
        for address in addresses:
            if deadline.expired:
                break
            pool = _connection_pool(
                target,
                address,
                urllib3.Timeout(
                    connect=timeout[0],
                    read=timeout[1],
                    total=max(deadline.remaining(), _MIN_TOTAL_SECONDS),
                ),
                deadline,
            )
            response = None
            try:
                response = pool.urlopen(
                    method,
                    target.path_and_query,
                    body=body,
                    headers=request_headers,
                    redirect=False,
                    retries=False,
                    assert_same_host=False,
                    preload_content=False,
                    decode_content=False,
                )
                return _read_guarded(response, max_bytes, deadline, decode_content)
            except GuardError:
                raise
            except (urllib3_exceptions.HTTPError, OSError) as err:
                last_error = err
                if not _is_connect_failure(err) or deadline.expired:
                    break
            except ValueError:
                # http.client refuses a header value with a line break and puts the whole value,
                # so also a credential, in its message. Nothing has been sent at that point.
                reason = REASON_HEADER if response is None else REASON_TRANSPORT
                raise GuardError(reason) from None
            finally:
                if response is not None:
                    response.release_conn()
                    response.close()
                pool.close()
    finally:
        deadline.disarm()
    raise GuardError(REASON_TRANSPORT) from last_error


def _read_guarded(
    response: urllib3.BaseHTTPResponse, max_bytes: int, deadline: _Deadline, decode_content: bool
) -> GuardedResponse:
    """Check a response's status and encoding, then read its body within the caps.

    Args:
        response: A streaming urllib3 response.
        max_bytes: Maximum body size.
        deadline: The request's deadline. Reading stops once it has passed.
        decode_content: Decompress an encoded body instead of refusing it.

    Returns:
        The bounded response.

    Raises:
        GuardError: For a redirect, an encoded body, an oversize success body, or a read that
            runs past the deadline.
    """
    status = int(response.status)
    headers: dict[str, str] = {}
    for key, value in response.headers.items():
        lower_key = str(key).lower()
        str_value = str(value)
        if lower_key in headers:
            headers[lower_key] = f"{headers[lower_key]}, {str_value}"
        else:
            headers[lower_key] = str_value
    if 300 <= status < 400:
        raise GuardError(REASON_REDIRECT, status_code=status)
    encoding = headers.get("content-encoding", "identity").lower()
    if encoding not in {"", "identity"} and not decode_content:
        raise GuardError(REASON_ENCODING)

    def chunks() -> Iterator[bytes]:
        for chunk in response.stream(STREAM_CHUNK_SIZE, decode_content=decode_content):
            if deadline.expired:
                raise GuardError(REASON_TRANSPORT)
            yield chunk

    try:
        check_declared_length(headers.get("content-length"), max_bytes)
        body = read_capped_body(chunks(), max_bytes)
    except ResponseTooLarge:
        if status >= 400:
            return GuardedResponse(status, b"", headers)
        raise GuardError(REASON_TOO_LARGE, status_code=status) from None
    # A shut-down socket reads as the end of the body, so a body cut short by the deadline must
    # be refused here rather than returned as if it were complete.
    if deadline.expired:
        raise GuardError(REASON_TRANSPORT)
    return GuardedResponse(status, body, headers)
