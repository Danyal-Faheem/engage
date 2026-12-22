"""A real HTTP(S) server on loopback that records requests, for outbound-HTTP tests."""

from __future__ import annotations

import http.server
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass
class RecordedRequest:
    """One request a LocalServer received."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class StubResponse:
    """What a LocalServer answers with."""

    status: int = 200
    body: bytes = b""
    headers: Mapping[str, str] | Sequence[tuple[str, str]] = field(default_factory=dict)
    chunks: Iterable[bytes] | None = None  # streamed after the headers, with no Content-Length
    delay: float = 0.0  # seconds to wait before answering


class LocalServer:
    """A real HTTP(S) server on 127.0.0.1:<ephemeral port> that records what it receives."""

    def __init__(self, tls: tuple[str, str] | None = None) -> None:
        """Start serving on an ephemeral loopback port.

        Args:
            tls: Optional (certificate path, key path); serves HTTPS when given.
        """
        self.requests: list[RecordedRequest] = []
        self.server_names: list[str | None] = []
        self.responder: Callable[[RecordedRequest], StubResponse] = lambda _req: StubResponse(404)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # one request per connection, so streaming just ends

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                recorded = RecordedRequest(
                    self.command,
                    self.path,
                    {key.lower(): value for key, value in self.headers.items()},
                    self.rfile.read(length) if length else b"",
                )
                outer.requests.append(recorded)
                stub = outer.responder(recorded)
                if stub.delay:
                    time.sleep(stub.delay)
                try:
                    self.send_response(stub.status)
                    header_items = (
                        stub.headers.items() if isinstance(stub.headers, Mapping) else stub.headers
                    )
                    for key, value in header_items:
                        self.send_header(key, value)
                    if stub.chunks is None:
                        self.send_header("Content-Length", str(len(stub.body)))
                    self.end_headers()
                    if stub.chunks is None:
                        self.wfile.write(stub.body)
                    else:
                        for chunk in stub.chunks:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client gave up on an oversize body, as intended

            do_GET = _handle  # noqa: N815
            do_POST = _handle  # noqa: N815

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.scheme = "http"
        if tls is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            context.sni_callback = lambda _sock, name, _ctx: self.server_names.append(name)
            self._httpd.socket = context.wrap_socket(self._httpd.socket, server_side=True)
            self.scheme = "https"
        self.port: int = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop serving and release the port."""
        self._httpd.shutdown()
        self._httpd.server_close()
