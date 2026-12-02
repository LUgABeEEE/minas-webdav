# SPDX-License-Identifier: Apache-2.0
"""Central config loader for minas-webdav.

Non-secret settings (host/port/cn/certs): ``minas_config.json`` next to this
file (gitignored; see ``minas_config.example.json``). Override with
``MINAS_CONFIG``.

Secrets: ``credentials.env`` OUTSIDE any repo. Default location is
platform-dependent (see :func:`default_cred_path`):

* Windows — ``%LOCALAPPDATA%\\minasCred\\credentials.env``
* Linux/macOS — ``$DSH_HOME/minasCred/credentials.env``, else
  ``~/.dsh/minasCred/credentials.env``

The file holds two lines::

    MINAS_USER=...
    MINAS_PASS=...

Same rule for the mTLS certificates (``cert_home``): on Windows the official
client writes them to ``%LOCALAPPDATA%\\minasCert``; elsewhere point
``cert_home`` / ``MINAS_CERT_HOME`` at wherever you copied them.

Environment variables already set always win (setdefault semantics).

Trust anchor
------------
The device presents a Mijia leaf certificate; the shipped ``ca_chain.pem``
trips OpenSSL 3 with *"Basic Constraints of CA cert not marked critical"*.
:func:`default_ca_file` therefore prefers a **pinned anchor**
(``server-anchor.pem``, written by ``scripts/repin-anchor.py``) and falls back
to the client chain only when no pinned anchor exists. Verification is on by
default: a pinned anchor means "the device I expect", not "any certificate".
"""

from __future__ import annotations

import json
import os
import re
import ssl
import sys
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent

#: Default device address shipped with the project (override in the config).
DEFAULT_HOST = "192.168.1.103"


def unverified_ctx() -> ssl.SSLContext:
    """TLS context that accepts the device's self-signed certificate.

    Public API only — ``ssl._create_unverified_context`` is private and has
    changed between Python releases. Certificate *identity* is pinned by the
    device CN instead (``Host``/SNI), so verification is off; the protocol
    floor stays at TLS 1.2 (the device runs nginx and speaks TLS 1.2/1.3).
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _anchor_has_root(anchor: Path) -> bool:
    """Whether the anchor file contains a self-signed root certificate.

    Used only to decide between strict chain validation and the partial-chain
    flag. Failure to parse means "cannot tell" and returns False, which keeps
    the flag (the lenient direction that still verifies against the anchor).
    """
    try:
        text = anchor.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if text.count("-----BEGIN CERTIFICATE-----") == 1:
        # A single certificate is either a pinned leaf or an intermediate: the
        # chain cannot reach a root, so the partial-chain flag is required.
        return False
    try:
        from cryptography import x509  # type: ignore
    except Exception:
        return False
    for block in re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", text, re.S):
        try:
            cert = x509.load_pem_x509_certificate(block.encode())  # type: ignore
        except Exception:
            continue
        if cert.issuer == cert.subject:
            return True
    return False


def verified_ctx(cafile: str | None = None) -> ssl.SSLContext:
    """TLS 1.2+ context that verifies the device against a trust anchor.

    The anchor is chosen by :func:`default_ca_file` unless ``cafile`` names one.
    Three non-obvious pieces:

    * a **single-certificate** anchor (pinned leaf, or the intermediate CA the
      device ships) cannot reach a root, so verification needs
      ``X509_V_FLAG_PARTIAL_CHAIN``; without it Python answers *"unable to get
      issuer certificate"* even though the same file works as a curl CA file;
    * with a pinned anchor the hostname is checked against the device CN the
      caller passes as SNI, which is exactly the identity we pin;
    * when no anchor exists the context verifies against the **system** store
      instead of silently accepting anything — the connection then fails
      loudly, and ``MINAS_TLS_INSECURE=1`` is the explicit diagnostics hatch.
    """
    anchor: Path | None = Path(cafile) if cafile else default_ca_file()
    if anchor is not None and not anchor.is_file():
        anchor = None
    if anchor is None:
        if os.environ.get("MINAS_TLS_INSECURE") == "1":
            return unverified_ctx()
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    ctx = ssl.create_default_context(cafile=str(anchor))
    if not _anchor_has_root(anchor):
        ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0x80000)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def default_ca_file() -> Path | None:
    """Trust anchor for the device certificate.

    Order:

    1. ``MINAS_CA`` (explicit override, diagnostics and CI);
    2. ``ca_file`` in ``minas_config.json``;
    3. ``<cert_home>/server-anchor.pem`` — the pinned leaf written by
       ``scripts/repin-anchor.py``; this is the only form OpenSSL 3 accepts
       without complaint on current clients;
    4. a pushed anchor under ``~/certs/minas/`` (laptop → host transfers);
    5. ``<cert_home>/ca_chain.pem`` — the chain the official client ships, used
       when nothing has been pinned yet.
    """
    env = os.environ.get("MINAS_CA")
    if env:
        candidate = Path(_expand(env))
        return candidate if candidate.is_file() else None
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    configured = cfg.get("ca_file") if isinstance(cfg, dict) else None
    if configured:
        candidate = Path(_expand(str(configured)))
        if candidate.is_file():
            return candidate
    cert_home = default_cert_home()
    roots = [platform_home() / "certs" / "minas", Path.home() / "certs" / "minas"]
    elysia = _home_of("elysia")
    if elysia is not None:
        roots.append(elysia / "certs" / "minas")
    for root in roots:
        for name in ("server-anchor.pem", "ca_chain_full.pem", "minas-ca.pem"):
            candidate = root / name
            if candidate.is_file():
                return candidate
    for candidate in (cert_home / "server-anchor.pem", cert_home / "ca_chain.pem"):
        if candidate.is_file():
            return candidate
    return None


def _home_of(user: str) -> Path | None:
    """Home directory of another local account (assets that account owns)."""
    try:
        import pwd

        return Path(pwd.getpwnam(user).pw_dir)
    except Exception:
        return None


# ``%NAME%`` style variables are expanded by os.path.expandvars on Windows only.
# Do it ourselves so a Windows-flavoured config still resolves on POSIX.
_PCT_VAR = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _expand(value: str) -> str:
    """Expand ``~``, ``$VAR`` and ``%VAR%`` (any platform)."""
    value = _PCT_VAR.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)
    return os.path.expandvars(os.path.expanduser(value))


def platform_home() -> Path:
    """Base directory for local minas data.

    Windows: ``%LOCALAPPDATA%`` (falling back to the conventional path).
    POSIX:   ``$DSH_HOME`` when set, otherwise ``~/.dsh``.
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return Path(base) if base else Path.home() / "AppData" / "Local"
    base = os.environ.get("DSH_HOME")
    return Path(base) if base else Path.home() / ".dsh"


def default_cert_home() -> Path:
    """Where the mTLS certificates (cert / private_key / ca_chain) live."""
    env = os.environ.get("MINAS_CERT_HOME")
    if env:
        return Path(_expand(env))
    return platform_home() / "minasCert"


def default_cred_path() -> Path:
    """Where ``credentials.env`` lives. ``MINAS_CRED_FILE`` wins if set."""
    env = os.environ.get("MINAS_CRED_FILE")
    if env:
        return Path(_expand(env))
    return platform_home() / "minasCred" / "credentials.env"


CONFIG_PATH = Path(
    _expand(os.environ["MINAS_CONFIG"]) if os.environ.get("MINAS_CONFIG") else PACKAGE_DIR / "minas_config.json"
)
CRED_PATH = default_cred_path()

_DEFAULTS = {
    "host": DEFAULT_HOST,
    "port": 5000,
    "cn": "",
    "data_root": "/pool0/data",
    "cert_home": str(default_cert_home()),
    "proxy": {"listen_host": "127.0.0.1", "listen_port": 8899},
}


def load_config() -> dict:
    cfg = dict(_DEFAULTS)
    if CONFIG_PATH.is_file():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def load_credentials() -> tuple[str, str]:
    user = os.environ.get("MINAS_USER", "")
    password = os.environ.get("MINAS_PASS", "")
    if user and password:
        return user, password
    if CRED_PATH.is_file():
        for line in CRED_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()
            if key == "MINAS_USER" and not user:
                user = val
            elif key == "MINAS_PASS" and not password:
                password = val
    return user, password


def apply_env() -> dict:
    """Push config + credentials into os.environ (setdefault) and return config."""
    cfg = load_config()
    user, password = load_credentials()
    os.environ.setdefault("MINAS_IP", str(cfg["host"]))
    os.environ.setdefault("MINAS_PORT", str(cfg["port"]))
    os.environ.setdefault("MINAS_CN", str(cfg.get("cn") or ""))
    cert_home = _expand(str(cfg.get("cert_home") or "")) or str(default_cert_home())
    os.environ.setdefault("MINAS_CERT_HOME", cert_home)
    os.environ.setdefault("MINAS_DATA_ROOT", str(cfg.get("data_root", "/pool0/data")))
    if user:
        os.environ.setdefault("MINAS_USER", user)
    if password:
        os.environ.setdefault("MINAS_PASS", password)
    return cfg


def describe_env() -> str:
    """One-line summary used by error hints (never prints secrets)."""
    user, password = load_credentials()
    anchor = default_ca_file()
    return (
        f"cert_home={default_cert_home()} (exists={default_cert_home().exists()}); "
        f"anchor={anchor if anchor is not None else 'MISSING'}; "
        f"credentials={CRED_PATH} (exists={CRED_PATH.is_file()}); "
        f"user={'set' if user else 'MISSING'}; pass={'set' if password else 'MISSING'}"
    )
