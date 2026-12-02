# SPDX-License-Identifier: Apache-2.0
"""Recovery paths: certificate rotation, uncertain writes, derived device name.

Three behaviours are pinned here because each has a tempting wrong shortcut:

* on a verification failure, re-pin **once** and retry **once** — not loop, and
  not silently disable verification;
* a timed-out/failed MOVE is *uncertain*: the temp name's presence decides
  whether the rename happened, and only an absent temp name means "already
  done";
* the device name is derived from the local client certificate, never taken
  from an unverified peer.
"""

from __future__ import annotations

import os
import ssl
import unittest
from pathlib import Path
from unittest import mock

from minas_webdav import anchor as m_anchor
from minas_webdav import cli
from minas_webdav import client as m_client

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLIENT_CERT = FIXTURES / "client-cert.example.pem"
CLIENT_CN = "nas.0000000000.0123456789abcdef0123456789abcdef01234567.2"


class TestServerNameDerivation(unittest.TestCase):
    def test_server_role_is_zero(self):
        self.assertEqual(
            m_client.server_name_from_client_cn(CLIENT_CN),
            "nas.0000000000.0123456789abcdef0123456789abcdef01234567.0",
        )

    def test_unexpected_names_are_refused(self):
        for bad in ("", "nas.1.abc", "other.1.abc.2", "nas.x.abc.2", "nas.1.abc.dead", "nas.1..2"):
            with self.subTest(cn=bad), self.assertRaises(ValueError):
                m_client.server_name_from_client_cn(bad)

    def test_a_client_certificate_must_not_claim_the_server_role(self):
        with self.assertRaises(ValueError):
            m_client.server_name_from_client_cn("nas.0000000000.0123456789abcdef0123456789abcdef01234567.0")

    def test_cn_is_read_from_a_local_pem_without_network(self):
        self.assertEqual(m_client._cn_from_cert_file(str(CLIENT_CERT)), CLIENT_CN)
        self.assertEqual(m_client._cn_from_cert_file(str(FIXTURES / "missing.pem")), "")

    def test_resolve_prefers_local_derivation_over_the_peer(self):
        cert = (str(CLIENT_CERT), "/nonexistent/key.pem", "/nonexistent/ca.pem")
        with (
            mock.patch.object(m_client, "find_certs", return_value=cert),
            mock.patch.object(m_client.socket, "create_connection", side_effect=AssertionError("network used")),
        ):
            c = m_client.MinasWebDAV(ip="192.0.2.1")
            self.assertEqual(c._resolve_cn(), "nas.0000000000.0123456789abcdef0123456789abcdef01234567.0")


class TestCertificateRecovery(unittest.TestCase):
    def _client(self):
        c = m_client.MinasWebDAV(ip="192.0.2.1")
        c.username, c.password, c.server_cn = "u", "p", "nas.0.abc.0"
        return c

    def test_one_repin_and_one_retry(self):
        c = self._client()
        calls: list[str] = []

        def fake_send(method, path, body, headers, with_mtls):
            calls.append(method)
            if len(calls) == 1:
                raise ssl.SSLCertVerificationError("rotated")
            return 200, {}, b"ok"

        c._send = fake_send  # type: ignore[method-assign]
        with mock.patch.object(m_anchor, "pin", return_value={"present": True}) as pin:
            status, _, _ = c.request("GET", "/pool0/data/x")
        self.assertEqual(status, 200)
        self.assertEqual(pin.call_count, 1)
        self.assertEqual(len(calls), 2)

    def test_second_failure_does_not_repin_again(self):
        c = self._client()

        def always_fail(method, path, body, headers, with_mtls):
            raise ssl.SSLCertVerificationError("still rotated")

        c._send = always_fail  # type: ignore[method-assign]
        with mock.patch.object(m_anchor, "pin", return_value={"present": True}) as pin:
            with self.assertRaises(ssl.SSLCertVerificationError):
                c.request("GET", "/pool0/data/x")
        self.assertEqual(pin.call_count, 1)

    def test_insecure_hatch_can_disable_recovery(self):
        c = self._client()

        def always_fail(method, path, body, headers, with_mtls):
            raise ssl.SSLCertVerificationError("rotated")

        c._send = always_fail  # type: ignore[method-assign]
        with mock.patch.dict(os.environ, {"MINAS_NO_AUTO_REPIN": "1"}), mock.patch.object(m_anchor, "pin") as pin:
            with self.assertRaises(ssl.SSLCertVerificationError):
                c.request("GET", "/pool0/data/x")
        pin.assert_not_called()


class ReconcileClient:
    """A client whose MOVE outcome is deliberately ambiguous."""

    def __init__(
        self,
        *,
        tmp_present_after_move: bool,
        move_raises: bool = False,
        target_existed: bool = False,
        old_size: int = 3,
    ):
        self.tmp_present_after_move = tmp_present_after_move
        self.move_raises = move_raises
        self.target_existed = target_existed
        self.old_size = old_size
        self.calls: list[tuple[str, str]] = []
        self.moved = False
        self.target_size = old_size

    def request(self, method, path, body=None, headers=None, with_mtls=False):
        self.calls.append((method, path))
        if method == "DELETE":
            if path.endswith(cli.PUT_TMP_SUFFIX):
                self.tmp_present_after_move = False
            else:
                self.target_existed = False
                self.target_size = 0
            return 204, {}, b""
        if method == "PUT":
            if path.endswith(cli.PUT_TMP_SUFFIX):
                self.tmp_present_after_move = True
            else:
                self.moved = True
                self.target_size = 0  # filled by propfind below
            return 201, {}, b""
        if method == "MOVE":
            if self.move_raises:
                raise ConnectionResetError("connection reset mid-MOVE")
            return 500, {}, b""
        if method == "GET":
            return 200, {}, None
        return 499, {}, b""

    def propfind(self, path, depth="0", with_mtls=True):
        if path.endswith(cli.PUT_TMP_SUFFIX):
            return [{"size": 11}] if self.tmp_present_after_move else []
        if self.moved:
            return [{"size": 11}]
        return [{"size": self.old_size}] if self.target_existed else []


class TestUncertainWrites(unittest.TestCase):
    data = b"hello minas"
    remote = "/pool0/data/work/a.txt"

    def test_missing_temp_means_the_move_happened(self):
        c = ReconcileClient(tmp_present_after_move=False, move_raises=True)
        c.propfind = lambda path, depth="0", with_mtls=True: [{"size": 11}] if path == self.remote else []
        # After the raise, the temp is gone: reconciliation must accept the move
        # and never delete/overwrite the target.
        c.moved = True
        res = cli.safe_put(c, self.remote, self.data, verify="off")
        self.assertTrue(res["ok"], res)
        self.assertNotIn(("DELETE", self.remote), c.calls)

    def test_present_temp_blocks_a_blind_fallback_when_target_is_new(self):
        c = ReconcileClient(tmp_present_after_move=True, move_raises=False)
        res = cli.safe_put(c, self.remote, self.data, verify="off")
        self.assertFalse(res["ok"])
        self.assertNotIn(("DELETE", self.remote), c.calls)  # nothing to overwrite

    def test_existing_target_is_only_overwritten_after_the_temp_is_proven_there(self):
        c = ReconcileClient(tmp_present_after_move=True, move_raises=False, target_existed=True)
        c.target_size = 11  # same size as the new content: size alone would lie
        res = cli.safe_put(c, self.remote, self.data, verify="off")
        self.assertTrue(res["ok"], res)
        self.assertIn(("DELETE", self.remote), c.calls)


class TestProxyUpstream(unittest.TestCase):
    def test_sni_uses_the_device_cn_not_the_ip(self):
        """``HTTPSConnection`` defaults SNI to the host — here that is an IP."""
        from minas_webdav import proxy

        conn = proxy._Upstream("192.0.2.1", 5000, "nas.1.abc.0", context=ssl.create_default_context())
        captured: dict[str, object] = {}

        class FakeContext:
            def wrap_socket(self, sock, server_hostname=None):
                captured["sni"] = server_hostname
                return "wrapped"

        conn._context = FakeContext()  # type: ignore[assignment]
        with mock.patch.object(proxy.socket, "create_connection", return_value=object()):
            conn.connect()
        self.assertEqual(captured["sni"], "nas.1.abc.0")
        self.assertEqual(conn.sock, "wrapped")


class TestProbeDiscovery(unittest.TestCase):
    def test_probe_asks_the_device_when_no_credentials_are_configured(self):
        """`probe` is the self-check command, so it must not need credentials.env."""
        from minas_webdav import probe

        device = mock.Mock()
        device.username, device.password, device.server_cn = "u", "p", "nas.1.abc.0"
        with (
            mock.patch.dict(os.environ, {"MINAS_USER": "", "MINAS_PASS": ""}, clear=False),
            mock.patch("minas_webdav.client.MinasWebDAV", return_value=device),
            mock.patch("minas_webdav.cli.find_certs", return_value=None),
        ):
            rc = probe.run([])
            # Asserted inside the patch: patch.dict restores the env on exit.
            self.assertEqual(os.environ.get("MINAS_USER"), "u")
        device.discover.assert_called_once()
        self.assertEqual(rc, 3)  # stops at "no client certs", never touches the network


if __name__ == "__main__":
    unittest.main()
