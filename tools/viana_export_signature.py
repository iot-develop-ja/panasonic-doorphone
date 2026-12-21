#!/usr/bin/env python3
"""Write the cloud authentication value to a private file; it is never printed.

The value is derived from the registration of the official app (kiki.dat). Paste the
file's content into the "Cloud authentication value" field of the integration.

Example:
  python tools/viana_export_signature.py
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "panasonic_doorphone" / "viana"
SECRETS = Path("~/.doorphone-secrets").expanduser()
DEFAULT_APP_DIR = SECRETS / "c330" / "com.panasonic.psn.android.doorphoneconnect"


def load_viana():
    spec = importlib.util.spec_from_file_location(
        "viana_standalone", PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["viana_standalone"] = module
    spec.loader.exec_module(module)
    return module


def read_base_viana_id(app_dir: Path) -> str | None:
    db_dir = app_dir / "databases"
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("securitysettings.db", "securitysettings.db-wal", "securitysettings.db-shm"):
            if (db_dir / name).exists():
                shutil.copy(db_dir / name, tmp)
        conn = sqlite3.connect(str(Path(tmp) / "securitysettings.db"))
        try:
            row = conn.execute("select viana_id from baseinfo where viana_id is not null and viana_id != '' limit 1").fetchone()
        finally:
            conn.close()
    return row[0] if row else None


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR)
    parser.add_argument("--aes-key-file", type=Path, default=SECRETS / "kiki_aes_key.hex")
    parser.add_argument("--out", type=Path, default=SECRETS / "viana_signature.txt")
    parser.add_argument("--base-id-out", type=Path, default=SECRETS / "base_viana_id.txt", help="the base unit cloud ID, for the door camera picture")
    args = parser.parse_args()

    viana = load_viana()
    aes_key = bytes.fromhex(args.aes_key_file.expanduser().read_text().strip())
    signature = viana.decode_kiki((args.app_dir / "kiki.dat").read_bytes(), aes_key)
    out = args.out.expanduser()
    write_private(out, signature)
    print(f"wrote {len(signature)} characters to {out} (mode 600)")
    base_id = read_base_viana_id(args.app_dir)
    if base_id:
        base_out = args.base_id_out.expanduser()
        write_private(base_out, base_id)
        print(f"wrote the base unit cloud ID ({len(base_id)} characters) to {base_out} (mode 600)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
