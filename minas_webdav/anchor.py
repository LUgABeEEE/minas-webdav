# SPDX-License-Identifier: Apache-2.0
"""Pin and refresh the device certificate used as this machine's trust anchor.

Why a pinned anchor at all
--------------------------
The device presents a Mijia **leaf** certificate (CN = the device name). The
``ca_chain.pem`` the official client ships trips OpenSSL 3 with *"Basic
Constraints of CA cert not marked critical"*, and the Mijia root is installed on
no machine we own. Pinning the leaf gives a trust decision a person can reason
about: *this exact certificate is the device I mean*.

Consequence, and the reason this module exists: **the device certificate
rotates** (the official client renews it, roughly every three weeks). A stale
pinned anchor turns every request into a certificate error, which looks like a
credential problem but is not — so anything that reconnects must be able to
re-pin, and the freshness of the anchor is itself worth reporting.

Everything here is standard library, so it runs on Windows and POSIX alike.
"""

from __future__ import annotations

import datetime
import os
import socket
import ssl
from pathlib import Path
from typing import Any

from . import config as _mconf

#: Days of headroom before expiry that trigger an automatic re-pin.
REPIN_WINDOW_DAYS = 3


def anchor_path() -> Path:
    """Where the pinned anchor lives (``<cert_home>/server-anchor.pem``)."""
    return _mconf.default_cert_home() / "server-anchor.pem"


def fetch_leaf(ip: str, port: int = 5000, timeout: float = 10.0) -> bytes:
    """DER bytes of the certificate the device presents right now."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Pin the floor here too: this context only fetches a public certificate,
    # but an unpinned floor is an insecure protocol in CodeQL's eyes (and in
    # practice) wherever the context is built.
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection((ip, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock) as ssock:  # no SNI: only the leaf matters
            return ssock.getpeercert(binary_form=True)


def _decode(pem_path: Path) -> dict[str, Any]:
    info = ssl._ssl._test_decode_cert(str(pem_path))
    not_after = datetime.datetime.strptime(info["notAfter"], "%b %d %H:%M:%S %Y %Z")
    subject = dict(item for entry in info["subject"] for item in entry)
    return {
        "path": str(pem_path),
        "cn": subject.get("commonName", ""),
        "not_after": not_after,
        "not_after_iso": not_after.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def state(path: Path | None = None) -> dict[str, Any]:
    """Current anchor facts without contacting the device.

    Returns ``{"present": False}`` when nothing is pinned, so callers never have
    to catch a decode error to answer "is there an anchor".
    """
    target = path or anchor_path()
    if not target.is_file():
        return {"present": False, "path": str(target)}
    try:
        facts = _decode(target)
    except Exception as exc:  # malformed or truncated PEM
        return {"present": False, "path": str(target), "error": f"{type(exc).__name__}: {exc}"}
    # datetime.UTC is 3.11+; the project supports 3.10.
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    days_left = (facts["not_after"] - now).days
    facts.update(
        present=True,
        days_left=days_left,
        expired=days_left < 0,
        stale=days_left <= REPIN_WINDOW_DAYS,
    )
    return facts


def pin(ip: str, port: int = 5000, dest: Path | None = None) -> dict[str, Any]:
    """Fetch the device leaf and write it as the pinned anchor (mode 0600)."""
    target = dest or anchor_path()
    der = fetch_leaf(ip, port)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(ssl.DER_cert_to_PEM_cert(der), encoding="ascii")
    try:
        os.chmod(target, 0o600)
    except OSError:  # POSIX-only guarantee; Windows uses ACLs
        pass
    return state(target)


def ensure(ip: str, port: int = 5000, days: int = REPIN_WINDOW_DAYS) -> dict[str, Any]:
    """Re-pin when the anchor is missing, expired, or about to expire.

    Returns the anchor state with ``repinned`` telling the caller whether the
    device was contacted. A failed re-pin is reported, never raised: a caller
    with a still-valid anchor should keep working, and one without an anchor
    will fail at connect time with a message that points here.
    """
    current = state()
    if current["present"] and current["days_left"] > days:
        return {**current, "repinned": False}
    reason = "missing" if not current["present"] else f"expiring in {current['days_left']}d"
    try:
        pinned = pin(ip, port)
    except Exception as exc:
        return {**current, "repinned": False, "error": f"{reason}; re-pin failed: {type(exc).__name__}: {exc}"}
    return {**pinned, "repinned": True, "repin_reason": reason}
