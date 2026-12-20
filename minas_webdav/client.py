# SPDX-License-Identifier: Apache-2.0
"""Connection layer: mTLS context, device CN discovery, WebDAV client."""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import socket
import ssl
import time
from pathlib import Path
from typing import Any

from . import anchor as _anchor
from . import config as _mconf
from .davxml import parse_multistatus
from .paths import enc_path


def _cfg_default(key: str, fallback: str) -> str:
    """Config-file default for a module constant, without importing order traps."""
    try:
        return str(_mconf.load_config().get(key) or fallback)
    except Exception:
        return fallback


DEFAULT_NAS_IP = os.environ.get("MINAS_IP") or _cfg_default("host", _mconf.DEFAULT_HOST)
DEFAULT_WEBDAV_PORT = int(os.environ.get("MINAS_PORT") or _cfg_default("port", "5000"))
# Platform-aware: %LOCALAPPDATA%\minasCert on Windows, $DSH_HOME/minasCert
# (else ~/.dsh/minasCert) elsewhere. Avoids the old Path("")/"minasCert"
# relative-path fallback when LOCALAPPDATA was unset.
CERT_HOME = _mconf.default_cert_home()


def _cn_from_der(der: bytes) -> str:
    """Subject CN of a DER certificate, cross-platform.

    Tries the ``cryptography`` package, then the ``openssl`` CLI (ubiquitous on
    POSIX), then ``certutil -dump`` (Windows). Returns "" if none work.
    """
    # 1) cryptography (pure-python, no subprocess)
    try:
        from cryptography import x509  # type: ignore
        from cryptography.x509.oid import NameOID  # type: ignore

        attrs = x509.load_der_x509_certificate(der).subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        if attrs:
            return str(attrs[0].value).strip()
    except Exception:
        pass
    # 2) openssl CLI
    try:
        import subprocess
        import tempfile

        with tempfile.NamedTemporaryFile("wb", suffix=".der", delete=False) as fh:
            fh.write(der)
            path = fh.name
        try:
            out = subprocess.run(
                ["openssl", "x509", "-inform", "DER", "-in", path, "-noout", "-subject"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            m = re.search(r"CN\s*=\s*([^,/\n]+)", out.stdout or "")
            if m:
                return m.group(1).strip()
        finally:
            Path(path).unlink(missing_ok=True)
    except Exception:
        pass
    # 3) certutil -dump (Windows)
    try:
        import subprocess
        import tempfile

        tmp = Path(tempfile.gettempdir()) / "minas_peer.cer"
        tmp.write_bytes(der)
        out = subprocess.check_output(["certutil", "-dump", str(tmp)], stderr=subprocess.STDOUT)
        m = re.search(r"CN=([^,\r\n]+)", out.decode("utf-8", "replace"))
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def find_certs() -> tuple[str, str, str] | None:
    if not CERT_HOME.exists():
        return None
    certs = sorted(CERT_HOME.glob("*_cert.pem"), key=lambda p: p.stat().st_mtime, reverse=True)
    for cert in certs:
        uid_did = cert.name.replace("_cert.pem", "")
        key = CERT_HOME / f"{uid_did}_private_key.pem"
        ca = CERT_HOME / "ca_chain.pem"
        if key.exists() and ca.exists():
            return str(cert), str(key), str(ca)
    return None


def server_name_from_client_cn(cn: str) -> str:
    """Server identity derived from the *local client certificate's* CN.

    The device certificate and the client certificate share one namespace:
    ``nas.<uid>.<hash>.<role>``, where the server is role ``.0`` and the client
    certificate carries another number (measured ``.2`` on 2026-12-02). Deriving
    the server name here — instead of trusting whatever CN the peer presents —
    means identity comes from material this machine already holds, and works
    even when ``:443`` is unreachable.

    Raises ``ValueError`` for anything that is not exactly that shape, because a
    surprising CN is a reason to stop, not to guess.
    """
    labels = (cn or "").strip().split(".")
    if len(labels) != 4 or labels[0] != "nas":
        raise ValueError(f"unexpected client certificate CN: {cn!r}")
    if not labels[1].isdigit() or not labels[2] or not labels[3].isdigit():
        raise ValueError(f"unexpected client certificate CN: {cn!r}")
    if labels[3] == "0":
        raise ValueError("client certificate CN carries the server role (.0); refusing to derive from it")
    return f"{labels[0]}.{labels[1]}.{labels[2]}.0"


def _cn_from_cert_file(path: str | None) -> str:
    """Subject CN of a local PEM certificate, without third-party modules."""
    if not path:
        return ""
    try:
        info = ssl._ssl._test_decode_cert(path)  # type: ignore[attr-defined]
    except Exception:
        return ""
    for rdn in info.get("subject", ()):
        for key, value in rdn:
            if key == "commonName":
                return str(value)
    return ""


def resolve_server_cn(ip: str, port: int) -> str:
    """CN of the device certificate (used for Host/SNI).

    Prefers the local client certificate's namespace; falls back to probing the
    peer only when no cert trio is present.
    """
    return MinasWebDAV(ip, port)._resolve_cn()


def client_ctx() -> ssl.SSLContext:
    """TLS context for talking to the device, with mTLS when a cert trio exists.

    Measured 2026-11-01 and re-measured 2026-12-02 against the live device: the
    **WebDAV** endpoint (:5000) answers 207 with Basic auth alone — no client
    certificate required. Its 451 is the *missing Basic auth* response, not a
    missing client certificate. The client cert is only required by the LuCI
    pool-info API on :443 (no cert → HTTP 400), which `df` and credential
    auto-discovery use — so we still present it whenever it exists.

    Verification targets the pinned anchor (:func:`config.default_ca_file`), so
    the server certificate is checked against the device we expect rather than
    accepted blindly. A missing certificate trio does **not** downgrade to an
    unverified context: verification stays on (the system store is the fallback
    when no anchor is configured) and the connection fails closed.
    """
    certs = find_certs()
    ctx = _mconf.verified_ctx()
    if certs:
        cert, key, _ca = certs
        ctx.load_cert_chain(certfile=cert, keyfile=key)
    return _require_verified_hostname(ctx)


def _require_verified_hostname(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Enable hostname checking whenever certificate verification is on.

    ``MINAS_TLS_INSECURE=1`` (no anchor configured) yields ``CERT_NONE``, where
    Python rejects ``check_hostname=True``; every other context must check the
    name against the device CN.
    """
    if ctx.verify_mode != ssl.CERT_NONE:
        ctx.check_hostname = True
    return ctx


class MinasWebDAV:
    def __init__(self, ip: str = DEFAULT_NAS_IP, port: int = DEFAULT_WEBDAV_PORT):
        self.ip = ip
        self.port = port
        self.username = os.environ.get("MINAS_USER", "")
        self.password = os.environ.get("MINAS_PASS", "")
        self.server_cn = os.environ.get("MINAS_CN", "")
        self.alias_root = ""
        self._ctx = None
        self._repinned = False
        self._token = ""
        self._connected = False

    def _make_ctx(self, with_mtls: bool) -> ssl.SSLContext:
        """TLS context for one request. Verification is never disabled here:
        without a certificate trio the device is still verified (system store /
        anchor) and the connection fails closed on a mismatch."""
        ctx = _mconf.verified_ctx()
        certs = find_certs()
        if with_mtls and certs:
            cert, key, _ca = certs
            ctx.load_cert_chain(certfile=cert, keyfile=key)
        return _require_verified_hostname(ctx)

    def _resolve_cn(self) -> str:
        if self.server_cn:
            return self.server_cn

        # 1) Local material first: the client certificate shares the device's
        #    namespace, and its CN is already trusted (it came from the official
        #    client). Never take identity from an unverified peer if you can
        #    derive it from something you hold.
        certs = find_certs()
        if certs:
            try:
                self.server_cn = server_name_from_client_cn(_cn_from_cert_file(certs[0]))
                return self.server_cn
            except ValueError:
                pass  # unusual namespace: fall through to the TLS probe

        # 2) Read the CN from the peer certificate only after verifying it against
        #    the pinned anchor (system store when none — fails closed). Hostname
        #    checking waits until we know which name to expect; the verified
        #    certificate is the identity source.
        ctx = _mconf.verified_ctx()
        if ctx.verify_mode != ssl.CERT_NONE:
            ctx.check_hostname = False
        sock = socket.create_connection((self.ip, 443 if self.port == 5000 else self.port), timeout=8)
        try:
            ssock = ctx.wrap_socket(sock, server_hostname="x")
            der = ssock.getpeercert(binary_form=True)
            ssock.close()
        except Exception:
            # webdav port may not do 443 handshake the same; try webdav port
            sock.close()
            sock = socket.create_connection((self.ip, self.port), timeout=8)
            ssock = ctx.wrap_socket(sock, server_hostname="x")
            der = ssock.getpeercert(binary_form=True)
            ssock.close()
        # Parse the CN out of the DER cert, cross-platform (the old code shelled
        # out to `certutil`, which only exists on Windows).
        cn = _cn_from_der(der)
        if not cn:
            raise RuntimeError(
                "cannot parse server CN from cert; set `cn` in minas_config.json "
                "or MINAS_CN explicitly (needed for Host/SNI — the device rejects "
                "a bare IP/hostname)"
            )
        self.server_cn = cn
        return self.server_cn

    def discover(self) -> dict[str, Any]:
        """Fetch pool info via LuCI mTLS API (local tunnel or direct)."""
        certs = find_certs()
        if not certs:
            raise RuntimeError(
                f"certs not found under {CERT_HOME}; login the official client first "
                f"and/or copy the mTLS trio (*_cert.pem, *_private_key.pem, ca_chain.pem) "
                f"there, or set MINAS_CERT_HOME / cert_home to where they are. "
                f"[{_mconf.describe_env()}]"
            )
        cert, key, _ca = certs
        cn = self._resolve_cn()

        def attempt(host: str, port: int) -> dict[str, Any]:
            ctx = _mconf.verified_ctx()
            ctx.load_cert_chain(certfile=cert, keyfile=key)
            _require_verified_hostname(ctx)
            conn = http.client.HTTPSConnection(host, port, context=ctx, timeout=10)
            sock = socket.create_connection((host, port), timeout=10)
            try:
                ssock = ctx.wrap_socket(sock, server_hostname=cn)
            except Exception:
                sock.close()
                raise
            conn.sock = ssock
            body = b"{}"
            try:
                conn.request(
                    "POST",
                    "/cgi-bin/luci/filemgr/get_pool_info",
                    body=body,
                    headers={"Content-Type": "application/json", "Host": cn, "Content-Length": str(len(body))},
                )
                resp = conn.getresponse()
                data = resp.read()
            finally:
                conn.close()
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            payload = json.loads(data.decode("utf-8", "replace"))
            w = payload.get("data", {}).get("webDAV") or {}
            if not w.get("username"):
                raise RuntimeError("no webDAV creds in get_pool_info")
            return {"payload": payload, "username": w["username"], "password": w["password"]}

        hosts = [(self.ip, 443), ("127.0.0.1", 51087)]
        last_err = None
        for host, port in hosts:
            try:
                result = attempt(host, port)
            except ssl.SSLCertVerificationError as exc:
                # A rotated device certificate is the common cause; re-pin once
                # and retry the same candidate before giving up on it.
                last_err = f"{host}:{port} {type(exc).__name__}: {exc}"
                if not self._repin_after_verification_failure():
                    continue
                try:
                    result = attempt(host, port)
                except Exception as retry_exc:
                    last_err = f"{host}:{port} {type(retry_exc).__name__}: {retry_exc}"
                    continue
            except Exception as exc:
                last_err = f"{host}:{port} {type(exc).__name__}: {exc}"
                continue
            self.username = result["username"]
            self.password = result["password"]
            self.alias_root = str((result["payload"].get("data", {}).get("webDAV") or {}).get("alias_root", ""))
            self.server_cn = cn
            self._connected = True
            return result["payload"]
        raise RuntimeError(
            f"discover failed: {last_err} [{_mconf.describe_env()}]. "
            "If every candidate reports a certificate error, the pinned anchor is stale: "
            "run `python scripts/repin-anchor.py` (the official client rotates the device "
            "certificate, and a pinned anchor must be re-pinned after that)."
        )

    def ensure_auth(self) -> None:
        if self.username and self.password and self.server_cn:
            self._token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
            self._connected = True
            return
        if not self._connected:
            self.discover()
            self._token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()

    def _send(
        self,
        method: str,
        path: str,
        body: bytes | None,
        headers: dict[str, str],
        with_mtls: bool,
    ) -> tuple[int, dict[str, str], bytes]:
        """One request over one freshly opened TLS connection."""
        ctx = self._make_ctx(with_mtls=with_mtls)
        sock = socket.create_connection((self.ip, self.port), timeout=60)
        try:
            ssock = ctx.wrap_socket(sock, server_hostname=self.server_cn)
        except Exception:
            sock.close()
            raise
        conn = http.client.HTTPSConnection(self.ip, self.port, context=ctx, timeout=60)
        conn.sock = ssock
        try:
            conn.request(method, enc_path(path), body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k: v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _repin_after_verification_failure(self) -> bool:
        """Re-pin the device certificate after a verification failure.

        The device certificate rotates with the official client, and a pinned
        anchor does not follow it. The failure looks like an authentication
        problem, so the recovery is deliberately narrow: once per client, only
        for a verification error, and the caller retries exactly once.
        """
        if self._repinned or os.environ.get("MINAS_NO_AUTO_REPIN") == "1":
            return False
        self._repinned = True
        try:
            facts = _anchor.pin(self.ip, self.port)
        except Exception:
            return False
        return bool(facts.get("present"))

    def _luci_post(self, path: str, payload: dict[str, Any] | None, timeout: float = 20.0) -> dict[str, Any]:
        """One POST to the LuCI management API (:443, mTLS)."""
        certs = find_certs()
        if not certs:
            raise RuntimeError("mTLS certificate trio not found; log in the official client first")
        cert, key, _ca = certs
        cn = self._resolve_cn()
        body = json.dumps(payload or {}).encode()
        ctx = _mconf.verified_ctx()
        ctx.load_cert_chain(certfile=cert, keyfile=key)
        _require_verified_hostname(ctx)
        conn = http.client.HTTPSConnection(self.ip, 443, context=ctx, timeout=timeout)
        sock = socket.create_connection((self.ip, 443), timeout=timeout)
        try:
            ssock = ctx.wrap_socket(sock, server_hostname=cn)
        except Exception:
            sock.close()
            raise
        conn.sock = ssock
        try:
            conn.request(
                "POST",
                path,
                body=body,
                headers={"Content-Type": "application/json", "Host": cn, "Content-Length": str(len(body))},
            )
            resp = conn.getresponse()
            data = resp.read()
        finally:
            conn.close()
        if resp.status != 200:
            raise RuntimeError(f"{path} -> HTTP {resp.status}")
        return json.loads(data.decode("utf-8", "replace"))

    def luci_post(self, path: str, payload: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        """LuCI POST with the same one-shot certificate recovery as requests."""
        try:
            return self._luci_post(path, payload, timeout)
        except ssl.SSLCertVerificationError:
            if not self._repin_after_verification_failure():
                raise
            return self._luci_post(path, payload, timeout)

    def device_xxh3(self, path: str, attempts: int = 6) -> str:
        """XXH3-64 of a pool file, computed by the device itself.

        Returns ``""`` when the device will not answer (older firmware, hash
        still being computed, unknown path), so callers can fall back instead of
        treating "no answer" as "mismatch". ``code 1110`` is the documented
        "still computing" state; the official client polls it too.
        """
        if not self.alias_root:
            try:
                self.discover()
            except Exception:
                return ""
        full = f"{str(self.alias_root).rstrip('/')}{path}"
        delay = 0.3
        for _ in range(attempts):
            try:
                body = self.luci_post("/cgi-bin/luci/filemgr/xxHashsum", {"file": full})
            except Exception:
                return ""
            if body.get("code") == 0:
                return str((body.get("data") or {}).get("xxhashsum") or "").lower()
            if body.get("code") != 1110:
                return ""
            time.sleep(min(delay, 2.0))
            delay *= 1.5
        return ""

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        with_mtls: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        self.ensure_auth()
        headers = dict(headers or {})
        headers.setdefault("Authorization", "Basic " + self._token)
        headers.setdefault("Host", self.server_cn)
        headers.setdefault("Connection", "close")
        headers.setdefault("User-Agent", "minas-cli/1.0")
        if body is not None:
            headers["Content-Length"] = str(len(body))
        try:
            return self._send(method, path, body, headers, with_mtls)
        except ssl.SSLCertVerificationError:
            if not self._repin_after_verification_failure():
                raise
            return self._send(method, path, body, headers, with_mtls)

    def propfind(self, path: str, depth: str = "1", with_mtls: bool = False) -> list[dict[str, Any]]:
        body = (
            b'<?xml version="1.0"?>'
            b'<a:propfind xmlns:a="DAV:"><a:prop>'
            b"<a:displayname/><a:getcontentlength/><a:resourcetype/>"
            b"<a:getlastmodified/><a:creationdate/>"
            b"</a:prop></a:propfind>"
        )
        status, _, data = self.request(
            "PROPFIND",
            path,
            body=body,
            headers={"Content-Type": "application/xml", "Depth": depth},
            with_mtls=with_mtls,
        )
        if status not in (207, 200):
            raise RuntimeError(f"PROPFIND {path} -> HTTP {status}: {data[:200]!r}")
        return parse_multistatus(data.decode("utf-8", "replace"), self_prefix=path)

    def is_dir(self, path: str) -> bool:
        items = self.propfind(path, depth="0", with_mtls=True)
        return bool(items) and items[0]["is_dir"]
