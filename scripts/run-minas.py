#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the minas_webdav CLI / proxy against this machine's NAS.

Sets the non-secret bits (device address, pinned trust anchor) and hands every
remaining argument to ``python -m minas_webdav``. This is the entry point the
Windows logon task (``scripts/挂载NAS为N盘.ps1``) and the DSH tools use, so it
must stay usable as ``python scripts/run-minas.py proxy`` from any cwd.

WebDAV credentials are NOT read from a file by default: the device hands them
out over mTLS (LuCI ``get_pool_info``), so ``discover()`` finds them — the same
path the CLI and the MCP server use. ``credentials.env`` still wins when set.

Trust anchor: ``<cert_home>/server-anchor.pem``. It is re-pinned first when it
is missing or within a few days of expiry — a rotated device certificate must
never be mistaken for a credential problem.

Usage:  python scripts/run-minas.py <args for python -m minas_webdav>
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minas_webdav import anchor as _anchor  # noqa: E402
from minas_webdav import config as _mconf  # noqa: E402


def _prepare() -> None:
    cfg = _mconf.load_config()
    ip = os.environ.get("MINAS_IP") or str(cfg.get("host"))
    port = int(os.environ.get("MINAS_PORT") or cfg.get("port", 5000))
    os.environ.setdefault("MINAS_IP", ip)
    os.environ.setdefault("MINAS_PORT", str(port))

    facts = _anchor.ensure(ip, port)
    if facts.get("error"):
        print(f"warning: {facts['error']}", file=sys.stderr)
    elif facts.get("repinned"):
        print(
            f"re-pinned trust anchor ({facts.get('repin_reason')}): "
            f"{facts['cn']}, {facts['days_left']}d left",
            file=sys.stderr,
        )
    if facts.get("present"):
        os.environ.setdefault("MINAS_CA", facts["path"])


def main(argv: list[str] | None = None) -> int:
    _prepare()
    from minas_webdav.__main__ import main as package_main  # noqa: PLC0415

    return package_main(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
