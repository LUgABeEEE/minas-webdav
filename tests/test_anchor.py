# SPDX-License-Identifier: Apache-2.0
"""The pinned device-certificate anchor.

Two behaviours are pinned here because both have already caused silent
breakage in the field:

* a **single-certificate** anchor must set ``X509_V_FLAG_PARTIAL_CHAIN`` —
  without it Python answers "unable to get issuer certificate" for a file that
  works fine as a curl CA file;
* anchor freshness must be answerable without contacting the device, because
  the device certificate rotates with the official client and a stale pin is
  otherwise indistinguishable from an authentication failure.

The fixture is a throwaway self-signed certificate (no private key, never
validated against a device); it only has to be a parseable X.509 PEM.
"""

from __future__ import annotations

import os
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minas_webdav import anchor as m_anchor
from minas_webdav import config as mconf

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "device-anchor.example.pem"
FIXTURE_CN = "nas.0000000000.0123456789abcdef0123456789abcdef01234567.0"


class TestAnchorState(unittest.TestCase):
    def test_missing_anchor_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts = m_anchor.state(Path(tmp) / "nope.pem")
        self.assertFalse(facts["present"])
        self.assertIn("path", facts)

    def test_present_anchor_reports_freshness(self):
        facts = m_anchor.state(FIXTURE)
        self.assertTrue(facts["present"], facts)
        self.assertEqual(facts["cn"], FIXTURE_CN)
        self.assertGreater(facts["days_left"], 0)
        self.assertFalse(facts["expired"])
        self.assertFalse(facts["stale"])

    def test_anchor_path_defaults_to_cert_home(self):
        with mock.patch.dict(os.environ, {"MINAS_CERT_HOME": tempfile.gettempdir()}):
            self.assertEqual(m_anchor.anchor_path(), Path(tempfile.gettempdir()) / "server-anchor.pem")


class TestAnchorSelection(unittest.TestCase):
    def test_minas_ca_wins_when_it_exists(self):
        with mock.patch.dict(os.environ, {"MINAS_CA": str(FIXTURE)}):
            self.assertEqual(mconf.default_ca_file(), FIXTURE)

    def test_missing_minas_ca_falls_through(self):
        with mock.patch.dict(os.environ, {"MINAS_CA": str(FIXTURE) + ".absent"}):
            # No anchor configured anywhere else in a clean test environment.
            self.assertIsNone(mconf.default_ca_file())

    def test_single_cert_anchor_enables_partial_chain(self):
        ctx = mconf.verified_ctx(str(FIXTURE))
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertTrue(ctx.verify_flags & getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0x80000))

    def test_no_anchor_still_requires_a_certificate(self):
        with (
            mock.patch.dict(os.environ, {"MINAS_CA": ""}),
            mock.patch.object(mconf, "default_ca_file", return_value=None),
        ):
            ctx = mconf.verified_ctx()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_insecure_hatch_is_explicit(self):
        with (
            mock.patch.dict(os.environ, {"MINAS_TLS_INSECURE": "1"}),
            mock.patch.object(mconf, "default_ca_file", return_value=None),
        ):
            ctx = mconf.verified_ctx()
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)


class TestEnsure(unittest.TestCase):
    def test_fresh_anchor_is_not_refetched(self):
        with (
            mock.patch.object(m_anchor, "anchor_path", return_value=FIXTURE),
            mock.patch.object(m_anchor, "pin") as pin,
        ):
            facts = m_anchor.ensure("192.0.2.1", 5000)
        pin.assert_not_called()
        self.assertFalse(facts["repinned"])

    def test_stale_anchor_is_refetched(self):
        with (
            mock.patch.object(m_anchor, "anchor_path", return_value=FIXTURE),
            mock.patch.object(m_anchor, "state") as state,
            mock.patch.object(m_anchor, "pin", return_value=m_anchor.state(FIXTURE)) as pin,
        ):
            state.side_effect = [{"present": True, "days_left": 1}]
            facts = m_anchor.ensure("192.0.2.1", 5000)
        pin.assert_called_once()
        self.assertTrue(facts["repinned"])

    def test_failed_repin_is_reported_not_raised(self):
        with (
            mock.patch.object(m_anchor, "anchor_path", return_value=FIXTURE),
            mock.patch.object(m_anchor, "state", return_value={"present": False}),
            mock.patch.object(m_anchor, "pin", side_effect=OSError("unreachable")),
        ):
            facts = m_anchor.ensure("192.0.2.1", 5000)
        self.assertFalse(facts["repinned"])
        self.assertIn("re-pin failed", facts["error"])


if __name__ == "__main__":
    unittest.main()
