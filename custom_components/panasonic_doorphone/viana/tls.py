"""TLS context for the VIANA servers, which use Panasonic's own CA chain."""
from __future__ import annotations

import ssl
from pathlib import Path

CA_DIR = Path(__file__).parent / "ca"


def build_ssl_context(ca_dir: Path = CA_DIR) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    for path in sorted(ca_dir.glob("*.pem")):
        ctx.load_verify_locations(cafile=str(path))
    return ctx
