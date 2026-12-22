#!/usr/bin/env python3
"""Start wireless camera monitoring and count UDP and potential video RTP packets.
Close the official app first.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
import math
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))


def progress(*parts):
    print(*parts, flush=True)


async def run(args) -> int:
    from cryptography import x509
    import viana_monitor as common

    args.sip_mac_file = args.sip_mac_file or common.SECRETS / "sip_mac.txt"
    args.app_dir = args.app_dir or common.DEFAULT_APP_DIR
    viana = common.load_viana()
    mac = args.sip_mac_file.read_text().strip()
    cert = x509.load_der_x509_certificate((args.app_dir / "files" / "alps" / "alps.pem").read_bytes())
    from viana_standalone import wcam

    device_id = wcam.sipnum(mac, cert)
    started = asyncio.Event()
    local_ip = args.local_ip or common.local_ip_towards(args.base_ip)

    from viana_standalone.sip import SipRegistrar

    registrar = SipRegistrar(args.base_ip, args.sip_terminal, mac, local_ip)
    deadline = asyncio.get_running_loop().time() + args.wait
    budget = asyncio.timeout_at(deadline)
    async with AsyncExitStack() as cleanup:
        cleanup.callback(registrar.stop)
        try:
            async with budget:
                progress("SIP registering")
                await asyncio.wait_for(registrar.start(), 6)
                await asyncio.wait_for(registrar.registered.wait(), 6)
                progress("SIP registered")
                # Allow the initial NOTIFY exchange before HTTPS, as in viana_monitor.
                await asyncio.sleep(1)
                return await run_registered(args, common, viana, device_id, local_ip, deadline, cleanup, started)
        except TimeoutError:
            if not budget.expired():
                raise
            progress("--wait elapsed")
            return 0 if started.is_set() else 1


async def close_bounded(close):
    await asyncio.wait_for(close(), 3)


async def run_registered(args, common, viana, device_id, local_ip, deadline, cleanup, started):
    import aiohttp
    from viana_standalone import wcam

    session = aiohttp.ClientSession()
    cleanup.push_async_callback(close_bounded, session.close)

    if args.with_kick:
        progress("opening kick channel")
        args.signature_file = str(common.SECRETS / "viana_signature.txt")
        channel = await asyncio.wait_for(common.open_channel(viana, session, args), 12)
        cleanup.push_async_callback(close_bounded, channel.close)

    progress("binding UDP")
    udp_count = rtp_count = 0

    class Sink(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            nonlocal udp_count, rtp_count
            if addr[0] == args.base_ip:
                udp_count += 1
                if len(data) > 12 and data[0] >> 6 == 2 and data[1] & 127 == 97:
                    rtp_count += 1
                    if args.dump and rtp_count <= 400:
                        with open(args.dump, "ab") as f:
                            f.write(len(data).to_bytes(2, "big") + data)

    loop = asyncio.get_running_loop()
    import random

    transport = None
    for _ in range(50):
        candidate = random.randrange(50000, 60000, 2) if args.even_port else 0
        try:
            transport, _ = await asyncio.wait_for(
                loop.create_datagram_endpoint(Sink, local_addr=("0.0.0.0", candidate)), 2
            )
            break
        except OSError:
            continue
    if transport is None:
        raise OSError("cannot bind camera UDP socket")
    cleanup.callback(transport.close)

    def counts():
        progress("UDP from base", udp_count, "RTP PT97 candidates", rtp_count)

    def report():
        nonlocal timer
        counts()
        timer = loop.call_later(2, report)

    timer = loop.call_later(2, report)
    cleanup.callback(counts)
    cleanup.callback(lambda: timer.cancel())
    port = transport.get_extra_info("sockname")[1]
    request = wcam.camera_request(args.left, args.right, local_ip, port)
    await wcam.monitor_camera(
        args.base_ip, device_id, request, transport, deadline, started, asyncio.Event(),
        with_105=args.with_105, with_348=args.with_348, udp_keepalive=args.udp_keepalive,
        progress=progress,
    )
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-ip", required=True)
    p.add_argument("--udp-keepalive", action=argparse.BooleanOptionalAction, default=True,
                   help="send UDP after 347 confirmation and every 5 seconds (default: enabled)")
    p.add_argument("--local-ip")
    p.add_argument("--sip-terminal", required=True)
    p.add_argument("--sip-mac-file", type=Path)
    p.add_argument("--app-dir", type=Path)
    p.add_argument("--with-kick", action="store_true", help="also hold the cloud kick channel like the app does")
    p.add_argument("--with-105", action="store_true")
    p.add_argument("--with-348", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--even-port", action="store_true")
    p.add_argument("--dump", type=Path, help="append the first 400 RTP packets (length-prefixed) to this file")
    p.add_argument("--left", type=int, default=1)
    p.add_argument("--right", type=int, default=2)
    p.add_argument("--wait", type=float, default=6.0, help="total seconds including SIP and HTTPS setup")
    args = p.parse_args()
    if not math.isfinite(args.wait) or args.wait <= 0:
        p.error("--wait must be finite and positive")
    try:
        return asyncio.run(run(args))
    except Exception as exc:
        progress("failed", type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
