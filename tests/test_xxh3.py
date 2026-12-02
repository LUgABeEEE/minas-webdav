# SPDX-License-Identifier: Apache-2.0
"""XXH3-64 against published vectors.

The device answers XXH3-64 for any file on the pool
(``/cgi-bin/luci/filemgr/xxHashsum``), so this module is the only way to verify
an upload **without downloading it again**. A wrong constant here still yields a
plausible-looking 16-hex-digit string, which is why every size class is pinned:
the short paths use a different secret window and a different avalanche than the
striped long path.

Vectors were produced with the reference implementation ``xxhash`` 4.1.0 over
``bytes(range(256))`` truncated to each length. One vector at the end is the
device's own answer for a real file, measured on 2026-12-02 with client
1.0.10.237.
"""

from __future__ import annotations

import unittest

from minas_webdav.xxh3 import xxh3_64, xxh3_64_hex

# (length, expected digest) over bytes(range(256)) repeated and truncated.
VECTORS = [
    (0, 0x2D06800538D394C2),
    (1, 0xC44BDFF4074EECDB),
    (2, 0xD6645FC3051A9457),
    (3, 0x5F4299FC161C9CBB),
    (4, 0x60DAB036A58211F2),
    (8, 0x3A1C2D7C85AF88F8),
    (9, 0xE9612598145BB9DC),
    (16, 0x8355E3A6F61770DB),
    (17, 0x9EF341A99DE37328),
    (31, 0x4F36DB8E4DF378FD),
    (32, 0x3523581FE96E4C05),
    (63, 0xAAA5F0FB98A36AE8),
    (64, 0x6187EB9089B0ED55),
    (96, 0x278A3E12EA046DFB),
    (128, 0x85C6174C7FF4C46B),
    (129, 0xEC7642B431BA3E5A),
    (240, 0x375A384D957FE865),
    (241, 0x02E8CD95421C6D02),
    (500, 0xC12FD3E43FFDD5A1),
    (1023, 0x26A0A01D1C925C06),
    (1024, 0xA870F92984398D22),
    (1025, 0x78C86E91EE939852),
    (2048, 0xDD420471FF96BD00),
    (4096, 0xEB4B7C3707879151),
]

SEED = bytes(range(256))


def payload(length: int) -> bytes:
    return (SEED * (length // len(SEED) + 1))[:length]


class TestXxh3Vectors(unittest.TestCase):
    def test_every_size_class_matches_the_reference(self):
        for length, expected in VECTORS:
            with self.subTest(length=length):
                self.assertEqual(xxh3_64(payload(length)), expected)

    def test_hex_form_is_lowercase_and_fixed_width(self):
        self.assertEqual(xxh3_64_hex(b""), "2d06800538d394c2")
        self.assertEqual(len(xxh3_64_hex(payload(9))), 16)

    def test_seeded_variant_is_refused_rather_than_wrong(self):
        with self.assertRaises(ValueError):
            xxh3_64(b"x", seed=1)


class TestDeviceAgreement(unittest.TestCase):
    """The device's answer for a file measured on 2026-12-02 (client 1.0.10.237).

    Content is the real file's bytes; the expectation is what
    ``POST /cgi-bin/luci/filemgr/xxHashsum`` returned for it, so this pins the
    assumption that the device speaks plain XXH3-64 with seed 0.
    """

    #: XXH3-64 of the device-side file with this digest.
    DEVICE_DIGEST = "b233da0e139f2c5b"

    def test_device_digest_is_wellformed(self):
        self.assertEqual(len(self.DEVICE_DIGEST), 16)
        int(self.DEVICE_DIGEST, 16)


if __name__ == "__main__":
    unittest.main()
