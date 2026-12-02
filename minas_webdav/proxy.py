# SPDX-License-Identifier: Apache-2.0
"""Local WebDAV reverse proxy for Xiaomi Smart Storage (MINAS).
http://127.0.0.1:8899 -> https://<nas>:5000 with Basic auth.

The proxy is plain HTTP to a loopback port, so it is platform-neutral; it
exists because most WebDAV clients cannot do the device's mTLS/CN dance
themselves.

* Windows — feed it to WebClient (``net use`` / Explorer); see
  ``scripts/挂载NAS为N盘.ps1``.
* Linux — feed it to ``davfs2`` (``mount -t davfs http://127.0.0.1:8899/ /mnt/n``)
  or to any HTTP-speaking client. The CLI/MCP do **not** need the proxy.
"""

from __future__ import annotations

import base64
import http.client
import os
import re
import socket
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator
from urllib.parse import quote, urlsplit

from . import config as _mconf

# Bodies are pumped in fixed-size slices: a 4 GB PUT through a mounted drive must
# not turn into 4 GB of resident memory.
CHUNK_SIZE = 64 * 1024
LAST_CHUNK = b"0\r\n\r\n"


UP_HOST = ""
UP_PORT = 5000
UP_USER = ""
UP_PASS = ""
LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8899
UP_CN = ""
UP_ROOT = "/pool0/data"
TOKEN = ""
_ctx: ssl.SSLContext | None = None


def _init() -> None:
    global UP_HOST, UP_PORT, UP_USER, UP_PASS, LISTEN_HOST, LISTEN_PORT, UP_CN, UP_ROOT, TOKEN, _ctx
    from .cli import client_ctx, resolve_server_cn
    from .client import MinasWebDAV

    cfg = _mconf.apply_env()
    UP_HOST = cfg["host"]
    UP_PORT = int(cfg["port"])
    UP_USER = os.environ.get("MINAS_USER", "")
    UP_PASS = os.environ.get("MINAS_PASS", "")
    LISTEN_HOST = cfg.get("proxy", {}).get("listen_host", "127.0.0.1")
    LISTEN_PORT = int(cfg.get("proxy", {}).get("listen_port", 8899))
    UP_ROOT = str(cfg.get("data_root") or os.environ.get("MINAS_DATA_ROOT") or "/pool0/data")
    UP_CN = cfg.get("cn") or os.environ.get("MINAS_CN", "")

    # Credentials are normally not on disk: the device hands them out over mTLS
    # (LuCI get_pool_info), exactly like the CLI's auto-discovery. Without this
    # the proxy would authenticate with an empty user/password and every request
    # would come back 451 — which the client turns into a 502 that reads like a
    # network failure.
    client = MinasWebDAV(UP_HOST, UP_PORT)
    if not (UP_USER and UP_PASS):
        try:
            client.discover()
            UP_USER, UP_PASS = client.username, client.password
            os.environ.setdefault("MINAS_USER", UP_USER)
            os.environ.setdefault("MINAS_PASS", UP_PASS)
        except Exception as exc:  # noqa: BLE001 — keep the proxy startable and loud
            print(f"warning: WebDAV credential discovery failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    if not UP_CN:
        # Host/SNI must be the device CN — derive it locally, probe as fallback.
        UP_CN = client.server_cn or resolve_server_cn(UP_HOST, UP_PORT)
        os.environ["MINAS_CN"] = UP_CN
    TOKEN = base64.b64encode(f"{UP_USER}:{UP_PASS}".encode()).decode()
    # Present the client cert when it exists (needed by the LuCI pool API, not
    # by WebDAV itself — measured 2026-11-01).
    _ctx = client_ctx()


class _Upstream(http.client.HTTPSConnection):
    """HTTPS connection whose SNI/hostname check uses the device CN.

    ``HTTPSConnection`` puts ``server_hostname=self.host``, and ``host`` is the
    bare IP here. Verification is on, so that would fail with
    *"IP address mismatch"*: the certificate only carries the device CN.
    """

    def __init__(self, host: str, port: int, cn: str, **kwargs) -> None:
        super().__init__(host, port, **kwargs)
        self._cn = cn

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self._cn)
        except Exception:
            sock.close()
            raise


HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}

# Headers the proxy consumes or re-frames itself: forwarding them verbatim would
# either double the framing (transfer-encoding) or leave the client waiting for a
# 100-continue the device never sees (expect).
DROP = HOP | {"expect"}


class ChunkedError(ValueError):
    """Malformed ``Transfer-Encoding: chunked`` framing from the client."""


def iter_chunked(readline, read) -> Iterator[bytes]:
    """Decode a chunked body, yielding payload slices as they arrive.

    ``readline(n)`` returns one header line and ``read(n)`` up to n payload
    bytes (``io.BytesIO`` in the tests, ``rfile`` in the handler). Framing
    errors raise :class:`ChunkedError` so the handler can answer 400 instead of
    forwarding a silently truncated upload.
    """
    while True:
        line = readline(65536)
        if not line:
            raise ChunkedError("truncated chunk header")
        size_field = line.split(b";")[0].strip()
        try:
            size = int(size_field, 16)
        except ValueError as exc:
            raise ChunkedError(f"bad chunk size {size_field!r}") from exc
        if size == 0:
            while True:  # optional trailers, then the blank line
                trailer = readline(65536)
                if trailer in (b"\r\n", b"\n", b""):
                    return
        remaining = size
        while remaining:
            data = read(min(remaining, CHUNK_SIZE))
            if not data:
                raise ChunkedError("truncated chunk payload")
            remaining -= len(data)
            yield data
        if read(2) not in (b"\r\n", b"\n"):
            raise ChunkedError("missing CRLF after chunk")


def iter_exact(read, total: int) -> Iterator[bytes]:
    """Yield exactly ``total`` bytes, a slice at a time."""
    remaining = total
    while remaining:
        data = read(min(remaining, CHUNK_SIZE))
        if not data:
            raise ChunkedError("client closed before sending the declared body")
        remaining -= len(data)
        yield data


def request_body(headers, rfile) -> tuple[Iterator[bytes] | None, int | None]:
    """Work out how to pump the request body; return (slices, length).

    ``length`` is ``None`` for chunked input (the proxy re-frames it for the
    device) and the requested body is ``None`` when there is none. Raises
    ValueError on framing the proxy cannot honour.
    """
    if "chunked" in (headers.get("Transfer-Encoding") or "").lower():
        return iter_chunked(rfile.readline, rfile.read), None
    raw = headers.get("Content-Length")
    if raw is None:
        return None, None
    try:
        length = int(raw)
    except ValueError as exc:
        raise ValueError(f"bad Content-Length {raw!r}") from exc
    if length < 0:
        raise ValueError("negative Content-Length")
    if length == 0:
        return None, 0
    return iter_exact(rfile.read, length), length


def chunk_frame(data: bytes) -> bytes:
    """Wrap one slice in HTTP/1.1 chunked framing."""
    return b"%x\r\n%s\r\n" % (len(data), data)


def map_to_root(path: str, root: str) -> str:
    """Expose ``root`` as the drive root of the proxy.

    WebDAV clients mount the proxy at ``/`` and immediately PROPFIND ``/`` plus
    ``/DavWWWRoot``-style paths. The device answers 451 for ``/`` (its WebDAV
    share lives under the data root), which is exactly why ``net use N:`` used to
    fail with "System error 67" even though every other request worked. Mapping
    ``/`` onto ``root`` makes a mounted drive show the storage pool, while paths
    that already start with the root are left untouched for CLI-style callers.
    """
    root = root.rstrip("/")
    if not root:
        return path
    if path in ("", "/"):
        return root + "/"
    if path == root or path.startswith(root + "/") or path.startswith(root + "?"):
        return path
    return root + path


def ascii_path(path: str) -> str:
    """Keep already-encoded paths; encode raw non-ascii for upstream."""
    try:
        path.encode("ascii")
        return path
    except UnicodeEncodeError:
        parts = path.split("/")
        return "/".join(quote(p, safe="") if p else p for p in parts)


def sanitize_target(raw: str) -> str:
    """Validate a client request-target and return it unchanged when safe.

    Only *origin-form* targets (``/path?query``) are accepted. A client can send
    an absolute-form target (``GET http://evil/x HTTP/1.1``), a network-path
    reference (``//evil/x``) or inject CR/LF; forwarding any of those upstream
    would let a local caller steer the request line sent to the device (CodeQL
    ``py/partial-ssrf``). The upstream host/port stay fixed either way.
    """
    if not raw:
        raise ValueError("empty request target")
    if any(ch in raw for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError("control character or whitespace in request target")
    if not raw.startswith("/"):
        raise ValueError("only origin-form request targets are supported")
    if raw.startswith("//"):
        raise ValueError("network-path references are not allowed")
    return raw


def rewrite_destination(value: str) -> str:
    """Reduce a client ``Destination`` header to the path-only form the device wants.

    WebDAV clients (Explorer, davfs2) send an absolute URL such as
    ``http://127.0.0.1:8899/a/b``; the device rejects a URL in ``Destination``
    (400) and only accepts a percent-encoded path. Without this rewrite a
    MOVE/COPY through the proxy fails.
    """
    raw = value.strip()
    if "://" in raw:
        raw = urlsplit(raw).path or "/"
    elif raw.startswith("//"):
        raw = "/" + raw.lstrip("/")
    if not raw.startswith("/"):
        raw = "/" + raw
    return ascii_path(sanitize_target(raw))


def proppatch_response(path: str, body: bytes) -> bytes:
    """Answer ``PROPPATCH`` locally with a 207 echo.

    The device answers 405 to PROPPATCH, and Windows WebClient treats that as
    fatal: it uploads the file, sees the property update fail, deletes the file
    and reports "the device attached to the system is not functioning". Echoing
    the requested properties back as ``200 OK`` is what a WebDAV server that
    cannot store dead properties is supposed to do.
    """
    match = re.search(rb"<(?:[A-Za-z_][\w.-]*:)?prop\b[^>]*>(.*?)</(?:[A-Za-z_][\w.-]*:)?prop>", body, re.S)
    inner = match.group(1) if match else b""
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<D:multistatus xmlns:D="DAV:"><D:response>'
        b"<D:href>" + ascii_path(path).encode() + b"</D:href>"
        b"<D:propstat><D:prop>" + inner + b"</D:prop>"
        b"<D:status>HTTP/1.1 200 OK</D:status></D:propstat>"
        b"</D:response></D:multistatus>"
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))
        sys.stderr.flush()

    def _bad_request(self, message: str) -> None:
        body = message.encode("utf-8", "replace")
        self.close_connection = True
        self.send_response(400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _proxy(self, method):
        if os.environ.get("MINAS_PROXY_DEBUG"):
            # Debugging aid: mounted-drive clients (WebClient, davfs2) send header
            # combinations that are impossible to guess from `curl`.
            head = {k: v for k, v in self.headers.items() if k.lower() != "authorization"}
            sys.stderr.write(f"DEBUG {method} {self.path} headers={head!r}\n")
            sys.stderr.flush()
        try:
            up_path = ascii_path(map_to_root(sanitize_target(self.path), UP_ROOT))
        except ValueError as exc:
            self._bad_request(str(exc))
            return
        expect = "100-continue" in (self.headers.get("Expect") or "").lower()
        try:
            body_slices, body_len = request_body(self.headers, self.rfile)
        except (ValueError, ChunkedError) as exc:
            self._bad_request(str(exc))
            return
        if expect and body_slices is not None:
            # The client holds the body until it sees this; the device never has
            # to deal with Expect, so the header is dropped below.
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            self.wfile.flush()
        conn = _Upstream(UP_HOST, UP_PORT, UP_CN, context=_ctx, timeout=120)
        headers_sent = False
        headers = {}
        for k, v in self.headers.items():
            if k.lower() in DROP:
                continue
            if k.lower() == "destination" and method in ("MOVE", "COPY"):
                # A mounted drive addresses the destination relative to "/", so it
                # needs the same root mapping as the request target.
                headers[k] = map_to_root(rewrite_destination(v), UP_ROOT)
                continue
            headers[k] = v
        headers["Authorization"] = "Basic " + TOKEN
        headers["Host"] = UP_CN
        headers["Connection"] = "close"
        try:
            # Explicit framing: putrequest + putheader + a manual pump means the
            # body is never materialised, while the device still gets a clean
            # Content-Length (or chunked, when the client used chunked).
            conn.putrequest(method, up_path, skip_host=True, skip_accept_encoding=True)
            for k, v in headers.items():
                conn.putheader(k, v)
            # Always declare the body length, even when it is zero: WebClient opens
            # a file with a `Content-Length: 0` PUT, and a request with neither
            # Content-Length nor Transfer-Encoding makes the device answer 500
            # (measured 2026-11-05 against nginx/1.24.0).
            if body_slices is not None and body_len is None:
                conn.putheader("Transfer-Encoding", "chunked")
            else:
                conn.putheader("Content-Length", str(body_len or 0))
            conn.endheaders()
            if body_slices is not None:
                for piece in body_slices:
                    conn.send(chunk_frame(piece) if body_len is None else piece)
                if body_len is None:
                    conn.send(LAST_CHUNK)
            resp = conn.getresponse()
            status = resp.status
            # Windows WebClient prefers 200 over 204 for DELETE/LOCK
            if method in ("DELETE", "MKCOL", "UNLOCK") and status == 204:
                status = 200
            self.close_connection = True
            self.send_response(status, resp.reason if status != 200 else "OK")
            # Never echo upstream framing values blindly: a compromised or buggy
            # device could smuggle CR/LF into a header we re-emit
            # (CodeQL py/http-response-splitting).
            up_len = resp.getheader("Content-Length")
            if up_len is not None and not up_len.strip().isdigit():
                up_len = None
            up_chunked = "chunked" in (resp.getheader("Transfer-Encoding") or "").lower()
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in HOP and lk not in ("content-length", "transfer-encoding"):
                    continue
                if lk in ("content-length", "transfer-encoding"):
                    continue  # re-emitted below, framed for this hop
                if "\r" in v or "\n" in v or "\r" in k or "\n" in k:
                    continue  # header injection attempt -> drop it
                self.send_header(k, v)
            bodyless = method == "HEAD" or status in (204, 304)
            if bodyless:
                if method == "HEAD" and up_len is not None:
                    self.send_header("Content-Length", up_len)
            elif up_len is not None and not up_chunked:
                self.send_header("Content-Length", up_len)
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.send_header("MS-Author-Via", "DAV")
            self.end_headers()
            headers_sent = True
            if not bodyless:
                chunked_out = up_len is None or up_chunked
                while True:
                    data = resp.read(CHUNK_SIZE)
                    if not data:
                        break
                    self.wfile.write(chunk_frame(data) if chunked_out else data)
                if chunked_out:
                    self.wfile.write(LAST_CHUNK)
        except Exception as e:
            # Headers may already be on the wire, so the only honest signal left
            # is to abort the connection instead of appending a 502 body.
            msg = f"{type(e).__name__}: {e}".encode()
            self.close_connection = True
            if headers_sent:
                try:
                    self.wfile.write(msg)
                except OSError:
                    pass
            else:
                self.send_response(502)
                self.send_header("Content-Length", str(len(msg)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(msg)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def do_GET(self):
        self._proxy("GET")

    def do_HEAD(self):
        self._proxy("HEAD")

    def do_PUT(self):
        self._proxy("PUT")

    def do_POST(self):
        self._proxy("POST")

    def do_DELETE(self):
        self._proxy("DELETE")

    def do_OPTIONS(self):
        self._proxy("OPTIONS")

    def do_PROPFIND(self):
        self._proxy("PROPFIND")

    def do_PROPPATCH(self):
        # Answered locally: the device returns 405, which WebClient turns into a
        # failed copy (it uploads, then deletes the file again).
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        payload = proppatch_response(self.path, body)
        self.close_connection = True
        self.send_response(207, "Multi-Status")
        self.send_header("Content-Type", 'application/xml; charset="utf-8"')
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.send_header("MS-Author-Via", "DAV")
        self.end_headers()
        self.wfile.write(payload)

    def do_MKCOL(self):
        self._proxy("MKCOL")

    def do_COPY(self):
        self._proxy("COPY")

    def do_MOVE(self):
        self._proxy("MOVE")

    def do_LOCK(self):
        self._proxy("LOCK")

    def do_UNLOCK(self):
        self._proxy("UNLOCK")


def run(argv: list[str] | None = None) -> int:
    """Start the loopback reverse proxy.

    ``argv`` exists for symmetry with the other entry points, because
    ``__main__.py`` dispatches ``python -m minas_webdav proxy ...`` with the
    remaining arguments. (It used to take no parameter, so ``-m ... proxy``
    died with ``TypeError: run() takes 0 positional arguments``.) Settings come
    from ``minas_config.json`` / environment, so extra arguments are reported
    and ignored rather than silently swallowed. The ``minas-webdav-proxy``
    console script calls this with no arguments.
    """
    if argv:
        print(
            f"proxy: ignoring extra arguments {argv!r}; "
            "configure via minas_config.json (proxy.listen_host/listen_port) or env",
            file=sys.stderr,
        )
    _init()
    httpd = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    httpd.daemon_threads = True
    print(f"proxy http://{LISTEN_HOST}:{LISTEN_PORT} -> https://{UP_HOST}:{UP_PORT}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(run())
