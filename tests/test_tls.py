# SPDX-License-Identifier: Apache-2.0
"""TLS trust behaviour for the device connection.

Two things are pinned here:

* the protocol floor never falls back below TLS 1.2 (CodeQL
  ``py/insecure-protocol`` flagged exactly that before it was pinned);
* verification is never silently disabled: ``client_ctx()``,
  ``MinasWebDAV._make_ctx()`` and the CN probe must fail closed when the mTLS
  certificate trio is missing, the anchor is wrong, or the hostname does not
  match. ``MINAS_TLS_INSECURE=1`` (no anchor configured) is the only hatch.

The handshake tests generate throwaway self-signed certificates at test time —
no private key is committed to the repository.
"""

from __future__ import annotations

import datetime
import os
import socket
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from minas_webdav import client as m_client
from minas_webdav import config as mconf
from minas_webdav.client import client_ctx

try:  # dev extra; the handshake tests are skipped when it is missing
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    HAS_CRYPTO = True
except Exception:  # pragma: no cover - depends on the optional dev extra
    HAS_CRYPTO = False

DEVICE_CN = "nas.0000000000.0123456789abcdef0123456789abcdef01234567.0"


class TestTlsFloor(unittest.TestCase):
    def test_unverified_ctx_requires_tls12(self):
        ctx = mconf.unverified_ctx()
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_verified_ctx_requires_tls12(self):
        ctx = mconf.verified_ctx()
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

    def test_client_ctx_without_certs_still_verifies(self):
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=None),
            mock.patch.dict(os.environ, {"MINAS_TLS_INSECURE": ""}),
        ):
            ctx = client_ctx()
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_missing_certs_never_downgrade_to_unverified(self):
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=None),
            mock.patch.object(mconf, "unverified_ctx", side_effect=AssertionError("unverified ctx used")),
            mock.patch.dict(os.environ, {"MINAS_TLS_INSECURE": ""}),
        ):
            self.assertEqual(client_ctx().verify_mode, ssl.CERT_REQUIRED)
            ctx = m_client.MinasWebDAV("192.0.2.1")._make_ctx(with_mtls=True)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


def _self_signed(cn: str):
    """Throwaway self-signed leaf certificate (CA:false) with the given CN."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert, key


class _TlsEchoServer:
    """Minimal one-shot-per-connection TLS server on 127.0.0.1."""

    def __init__(self, cert: Path, key: Path):
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(str(cert), str(key))
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with self._ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)
                    tls.sendall(b"ok")
            except Exception:
                try:
                    conn.close()
                except OSError:
                    # The failed TLS handshake may already have closed the socket.
                    pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            # Already closed by an earlier cleanup call; nothing left to do.
            pass


@unittest.skipUnless(HAS_CRYPTO, "cryptography is required for TLS handshake tests")
class TestTrustFailClosed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

        cert, key = _self_signed(DEVICE_CN)
        self.cert = self.dir / "device.pem"
        self.key = self.dir / "device.key"
        self.cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self.key.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        other, _ = _self_signed("other.example")
        self.other = self.dir / "other.pem"
        self.other.write_bytes(other.public_bytes(serialization.Encoding.PEM))

        self.server = _TlsEchoServer(self.cert, self.key)
        self.addCleanup(self.server.close)

    def _handshake(self, ctx: ssl.SSLContext, hostname: str) -> bytes:
        sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=10)
        try:
            with ctx.wrap_socket(sock, server_hostname=hostname) as tls:
                tls.sendall(b"x")
                return tls.recv(2)
        finally:
            try:
                sock.close()
            except OSError:
                # The TLS wrapper may have closed the underlying socket already.
                pass

    def test_matching_anchor_and_hostname_succeeds(self):
        # Positive control: both checks really pass against the pinned leaf.
        ctx = mconf.verified_ctx(str(self.cert))
        self.assertEqual(self._handshake(ctx, DEVICE_CN), b"ok")

    def test_wrong_anchor_is_rejected(self):
        ctx = mconf.verified_ctx(str(self.other))
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._handshake(ctx, DEVICE_CN)

    def test_hostname_mismatch_is_rejected(self):
        ctx = mconf.verified_ctx(str(self.cert))
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._handshake(ctx, "wrong.example")

    def test_no_anchor_does_not_trust_a_self_signed_peer(self):
        with (
            mock.patch.object(mconf, "default_ca_file", return_value=None),
            mock.patch.dict(os.environ, {"MINAS_TLS_INSECURE": ""}),
        ):
            ctx = mconf.verified_ctx()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._handshake(ctx, DEVICE_CN)

    def test_make_ctx_without_certs_verifies_against_public_anchor(self):
        # No client cert trio: still verified; a matching anchor succeeds...
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=self.cert),
        ):
            ctx = m_client.MinasWebDAV("127.0.0.1", self.server.port)._make_ctx(with_mtls=True)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(self._handshake(ctx, DEVICE_CN), b"ok")

        # ...and a wrong anchor is rejected, not ignored.
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=self.other),
        ):
            ctx = m_client.MinasWebDAV("127.0.0.1", self.server.port)._make_ctx(with_mtls=True)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._handshake(ctx, DEVICE_CN)

    def test_cn_probe_verifies_the_peer_certificate(self):
        # The fallback CN probe reads the CN from a *verified* peer certificate.
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=self.cert),
            mock.patch.object(mconf, "unverified_ctx", side_effect=AssertionError("unverified ctx used")),
        ):
            cn = m_client.MinasWebDAV("127.0.0.1", self.server.port)._resolve_cn()
        self.assertEqual(cn, DEVICE_CN)

    def test_cn_probe_rejects_an_untrusted_peer(self):
        with (
            mock.patch.object(m_client, "find_certs", return_value=None),
            mock.patch.object(mconf, "default_ca_file", return_value=self.other),
        ):
            with self.assertRaises(ssl.SSLCertVerificationError):
                m_client.MinasWebDAV("127.0.0.1", self.server.port)._resolve_cn()


if __name__ == "__main__":
    unittest.main()
