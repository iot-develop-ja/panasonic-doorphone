#!/usr/bin/env python3
"""Listen-only check of the VIANA kick channel using a registration taken from the official app.

Only the authentication request is sent. Secrets are never printed: the log shows
event types and times only.

Example:
  python tools/viana_listen.py --seconds 40 --aes-key-file ~/.doorphone-secrets/kiki_aes_key.hex
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import ssl
import sys
from datetime import datetime
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "panasonic_doorphone" / "viana"
DEFAULT_APP_DIR = Path("~/.doorphone-secrets/c330/com.panasonic.psn.android.doorphoneconnect").expanduser()


def load_viana():
    spec = importlib.util.spec_from_file_location(
        "viana_standalone", PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["viana_standalone"] = module
    spec.loader.exec_module(module)
    return module


def read_aes_key(args) -> bytes:
    if args.aes_key_file:
        return bytes.fromhex(Path(args.aes_key_file).expanduser().read_text().strip())
    if args.so and args.key_offset is not None:
        blob = Path(args.so).expanduser().read_bytes()
        return bytes(b ^ 0xFF for b in blob[args.key_offset : args.key_offset + 32])
    sys.exit("give --aes-key-file, or --so with --key-offset")


def build_ssl_context(app_dir: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    files = app_dir / "files"
    for name in ("249d350c.0", "f387163d.0"):
        path = files / name
        if path.exists():
            ctx.load_verify_locations(cafile=str(path))
    for name in ("Pana_cacert_2048.cer", "Pana_cacert_2048_JP.cer"):
        path = files / name
        if path.exists():
            ctx.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(path.read_bytes()))
    return ctx


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR)
    parser.add_argument("--aes-key-file")
    parser.add_argument("--so")
    parser.add_argument("--key-offset", type=lambda v: int(v, 0))
    parser.add_argument("--seconds", type=float, default=40.0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    viana = load_viana()

    kiki = (args.app_dir / "kiki.dat").read_bytes()
    signature = viana.decode_kiki(kiki, read_aes_key(args))
    print("identity: decoded OK")
    ctx = build_ssl_context(args.app_dir)

    def stamp() -> str:
        return datetime.now().strftime("%H:%M:%S")

    def on_notice(envelope) -> None:
        payload = envelope.json or {}
        print(
            f"{stamp()} notice root={envelope.root} command={envelope.command} kind={envelope.kind}"
            f" result={envelope.result_code} request={payload.get('request')} tags={envelope.tags}"
        )

    def on_ring(event) -> None:
        print(f"{stamp()} RING ringing={event.ringing}")

    async with aiohttp.ClientSession() as session:
        url = await viana.get_kick_url(session, signature, ssl_context=ctx)
        print("getUrl: OK (kick url obtained)")
        listener = viana.VianaListener(session, signature, ssl_context=ctx, on_notice=on_notice, on_ring=on_ring)
        try:
            await listener.connect_once(url, duration=args.seconds)
        except viana.VianaError as err:
            print(f"connection ended: {err}")
            return 1
    print(f"listened for {args.seconds:.0f}s without error")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
