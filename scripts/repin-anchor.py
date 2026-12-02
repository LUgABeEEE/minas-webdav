#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pin (or refresh) the device certificate as this machine's trust anchor.

The device certificate rotates when the official client renews it. A pinned
anchor that is no longer the device's certificate makes every request fail
verification — which reads like an auth failure but is not. Re-run this script
after a renewal, or let ``scripts/run-minas.py`` / the DSH plugin do it when the
anchor is missing or within a few days of expiry.

Writes ``<cert_home>/server-anchor.pem`` (0600). CLI::

    python scripts/repin-anchor.py [ip] [port]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minas_webdav import anchor as _anchor  # noqa: E402
from minas_webdav import config as _mconf  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    cfg = _mconf.load_config()
    parser = argparse.ArgumentParser(description="Pin the NAS device certificate as a trust anchor.")
    parser.add_argument("ip", nargs="?", default=str(cfg.get("host")), help="device address")
    parser.add_argument("port", nargs="?", type=int, default=int(cfg.get("port", 5000)), help="device TLS port")
    parser.add_argument("--quiet", action="store_true", help="print nothing on success")
    args = parser.parse_args(argv)

    try:
        facts = _anchor.pin(args.ip, args.port)
    except Exception as exc:
        print(f"re-pin failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if not args.quiet:
        print(f"pinned {facts['path']}")
        print(f"  CN={facts['cn']}")
        print(f"  notAfter={facts['not_after']} ({facts['days_left']}d left)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
