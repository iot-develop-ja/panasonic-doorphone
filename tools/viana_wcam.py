#!/usr/bin/env python3
"""Start wireless camera monitoring and count UDP and potential video RTP packets.
Close the official app first.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import math
from datetime import datetime
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))


def progress(*parts):
    print(*parts, flush=True)


def confirm_summary(reply):
    # Only expose protocol field names and numeric status values.
    numeric = {"result", "detail", "error", "errorCode", "status", "videoPort",
               "deviceNo", "deviceStatus", "cameraSpeed", "batteryStatus"}
    fields = numeric | {"data", "cameraArray", "request", "cameraKind", "recordStatus"}

    def safe(value, name=""):
        if isinstance(value, dict):
            out = {k: safe(v, k) for k, v in value.items() if k in fields}
            if len(out) < len(value):
                out["maskedFields"] = len(value) - len(out)
            return out
        if isinstance(value, list) and name == "cameraArray":
            return [safe(item) for item in value]
        if name in numeric and (type(value) is int or value is None or
                                (isinstance(value, str) and (not value or
                                 (len(value) <= 10 and value.removeprefix("-").isdigit())))):
            return value
        return "***"

    return json.dumps(safe(reply))


async def monitor_camera(call, request, transport, args, deadline):
    from viana_standalone.media import build_keepalive

    async def confirm(code):
        await asyncio.sleep(0.08 if code != 105 else 0.13)
        while True:
            progress("confirming", code)
            reply = await call("devm_confirm_result.cgi", code, None)
            if code == 347:
                progress("347 confirm", confirm_summary(reply))
            if reply.get("result") == 0:
                if code != 347:
                    progress("confirmed", code)
                return reply
            if reply.get("result") != 1:
                raise RuntimeError(f"confirmation failed for {code}")
            await asyncio.sleep(0.58 if code == 347 else 0.3)


    async def request_and_confirm(code, data):
        reply = await call("devm_request.cgi", code, data)
        if reply.get("result") != 0:
            raise RuntimeError(f"request failed for {code}")
        return await confirm(code)

    # The app gets an empty HTTP 200 for 1001 and goes straight to 347.
    now = datetime.now().astimezone()
    stamp = {
        "offsetUTC": int(now.utcoffset().total_seconds() // 60),
        "time": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.with_105:
        await request_and_confirm(105, {"dataInterfaceVer": 20350, **stamp})
    reply = await call("devm_keepalive.cgi", 1001, stamp)
    if reply.get("result", 0) != 0:
        raise RuntimeError("1001 rejected")
    progress("confirmed 1001 (HTTP)")
    result = await request_and_confirm(347, request)
    data = result.get("data")
    port = data.get("videoPort") if isinstance(data, dict) else None
    if isinstance(port, str) and port.isascii() and port.isdigit():
        port = int(port)
    if type(port) is not int:
        raise ValueError("missing or invalid videoPort in confirmed 347")
    if not 1 <= port <= 65535:
        raise ValueError("invalid confirmed video port")
    args.camera_started = True
    progress("confirmed 347 videoPort", port)
    loop = asyncio.get_running_loop()
    timer = None

    def send_keepalive():
        nonlocal timer
        transport.sendto(packet, (args.base_ip, port))
        progress(f"{len(packet)}-byte UDP sent to port", port)
        timer = loop.call_later(5.0, send_keepalive)

    try:
        if args.udp_keepalive:
            packet = build_keepalive(97, ssrc=0)
            send_keepalive()
        if not args.with_348:
            await asyncio.sleep(args.wait)
            return
        while loop.time() < deadline:
            next_request = loop.time() + 5.2
            await request_and_confirm(348, {"cameraSpeed": 0})
            await asyncio.sleep(max(0, min(deadline, next_request) - loop.time()))
    finally:
        if timer is not None:
            timer.cancel()


class RawHttps:
    """Single keep-alive TLS connection that sends headers in the official app's order."""

    def __init__(self, host):
        self.host = host
        self.reader = self.writer = None

    async def _connect(self):
        import ssl

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        self.reader, self.writer = await asyncio.open_connection(self.host, 443, ssl=ctx)

    async def post(self, path, body):
        if self.writer is None:
            await self._connect()
        head = (f"POST {path} HTTP/1.1\r\nAccept: application/json\r\n"
                f"Content-type: application/json\r\nContent-Length: {len(body)}\r\n"
                f"Host: {self.host}:443\r\nConnection: Keep-Alive\r\n\r\n")
        self.writer.write(head.encode() + body)
        await self.writer.drain()
        status = await self.reader.readline()
        length, chunked = 0, False
        while (line := await self.reader.readline()) not in (b"\r\n", b""):
            name, _, value = line.decode().partition(":")
            if name.lower() == "content-length":
                length = int(value)
            elif name.lower() == "transfer-encoding" and "chunked" in value.lower():
                chunked = True
        if chunked:
            data = b""
            while (size := int((await self.reader.readline()).strip() or b"0", 16)):
                data += await self.reader.readexactly(size)
                await self.reader.readexactly(2)
            await self.reader.readline()
        else:
            data = await self.reader.readexactly(length) if length else b""
        return status.decode().split(" ", 2)[1], data

    def close(self):
        if self.writer is not None:
            self.writer.close()
            self.reader = self.writer = None


async def post(conn, host, device_id, cgi, code, data):
    body = {"request": code, "inHouse": True}
    if data is not None:
        body["data"] = data
    payload = f"sipnum={device_id}&request={json.dumps(body, indent=4)}"
    confirm = cgi == "devm_confirm_result.cgi"
    status, raw = await conn.post(f"/cgi-bin/{cgi}", payload.encode())
    progress(code, "confirmation sent" if confirm else "sent")
    if status != "200":
        raise RuntimeError("unexpected HTTP status")
    text = raw.decode()
    if code == 1001 and not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        raise RuntimeError(f"invalid JSON for {code}") from None


async def run(args) -> int:
    from cryptography import x509
    import viana_monitor as common

    args.sip_mac_file = args.sip_mac_file or common.SECRETS / "sip_mac.txt"
    args.app_dir = args.app_dir or common.DEFAULT_APP_DIR
    viana = common.load_viana()
    mac = args.sip_mac_file.read_text().strip()
    cert = x509.load_der_x509_certificate((args.app_dir / "files" / "alps" / "alps.pem").read_bytes())
    device_id = f"{mac}@{cert.serial_number.to_bytes(16, 'big').decode('ascii')}"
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
                return await run_registered(args, common, viana, device_id, local_ip, deadline, cleanup)
        except TimeoutError:
            if not budget.expired():
                raise
            progress("--wait elapsed")
            return 0 if getattr(args, "camera_started", False) else 1


async def close_bounded(close):
    await asyncio.wait_for(close(), 3)


async def run_registered(args, common, viana, device_id, local_ip, deadline, cleanup):
    import aiohttp

    session = aiohttp.ClientSession()
    cleanup.push_async_callback(close_bounded, session.close)
    conn = RawHttps(args.base_ip)
    cleanup.callback(conn.close)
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
    request = {
        "isStopRecord": False,
        "enableFunctionsCamera": 1,
        "leftDeviceNo": args.left,
        "rightDeviceNo": args.right,
        "IPAddress": local_ip,
        "videoPort": port,
        "soundPort": -1,
        "isMultiCamera": True,
        "dispKind": 4,
    }
    async def call(cgi, code, data):
        if cgi != "devm_confirm_result.cgi":
            progress("sending", code)
        return await asyncio.wait_for(post(conn, args.base_ip, device_id, cgi, code, data), 10)

    async def stop():
        conn.close()
        try:
            await asyncio.wait_for(call("devm_request.cgi", 303, None), 3)
        except Exception:
            progress("303 cleanup failed")
            raise

    cleanup.push_async_callback(stop)
    await monitor_camera(call, request, transport, args, deadline)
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
