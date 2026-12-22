"""Wireless camera CGI monitoring over a persistent HTTPS connection."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

from .media import H264Depacketizer, build_keepalive, payload_offset


def sipnum(mac, certificate):
    serial = certificate.serial_number.to_bytes(16, "big").decode("ascii")
    return f"{mac}@{serial}"


def camera_request(left, right, local_ip, port):
    return {
        "isStopRecord": False,
        "enableFunctionsCamera": 1,
        "leftDeviceNo": left,
        "rightDeviceNo": right,
        "IPAddress": local_ip,
        "videoPort": port,
        "soundPort": -1,
        "isMultiCamera": True,
        "dispKind": 4,
    }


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


async def monitor_camera(host, device_id, request, transport, deadline, started, done,
                         *, with_105=False, with_348=True, udp_keepalive=True,
                         progress=lambda *parts: None):
    conn = RawHttps(host)
    needs_stop = False

    async def call(cgi, code, data):
        nonlocal needs_stop
        opening = code == 347 and cgi == "devm_request.cgi"
        if opening:
            needs_stop = True
        async with asyncio.timeout(10):
            reply = await post(conn, device_id, cgi, code, data)
        if opening and reply.get("result") != 0:
            needs_stop = False
        return reply

    try:
        async with asyncio.timeout_at(deadline):
            await _monitor(call, host, request, transport, started, done,
                           with_105, with_348, udp_keepalive, progress)
    finally:
        # A cancelled POST may leave an unread response on the connection.
        conn.close()
        if needs_stop:
            try:
                async with asyncio.timeout(3):
                    if (await call("devm_request.cgi", 303, None)).get("result", 0) != 0:
                        raise RuntimeError("303 rejected")
            finally:
                conn.close()


async def _monitor(call, host, request, transport, started, done,
                   with_105, with_348, udp_keepalive, progress):

    async def confirm(code):
        await asyncio.sleep(0.08 if code != 105 else 0.13)
        for _ in range(16):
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
        raise TimeoutError("confirmation timed out")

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
    if with_105:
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
    started.set()
    progress("confirmed 347 videoPort", port)
    loop = asyncio.get_running_loop()
    timer = None

    def send_keepalive():
        nonlocal timer
        transport.sendto(packet, (host, port))
        progress(f"{len(packet)}-byte UDP sent to port", port)
        timer = loop.call_later(5.0, send_keepalive)

    try:
        if udp_keepalive:
            packet = build_keepalive(97, ssrc=0)
            send_keepalive()
        if not with_348:
            await done.wait()
            return
        while not done.is_set():
            next_request = loop.time() + 5.2
            await request_and_confirm(348, {"cameraSpeed": 0})
            try:
                await asyncio.wait_for(done.wait(), max(0, next_request - loop.time()))
            except TimeoutError:
                pass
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


async def post(conn, device_id, cgi, code, data):
    body = {"request": code, "inHouse": True}
    if data is not None:
        body["data"] = data
    payload = f"sipnum={device_id}&request={json.dumps(body, indent=4)}"
    status, raw = await conn.post(f"/cgi-bin/{cgi}", payload.encode())
    if status != "200":
        raise RuntimeError("unexpected HTTP status")
    text = raw.decode()
    if code in (1001, 303) and not text.strip():
        return {}
    try:
        result = json.loads(text)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except ValueError:
        raise RuntimeError(f"invalid JSON for {code}") from None


class SnapshotReceiver(asyncio.DatagramProtocol):
    """Try plain RFC 6184 only. PT97 alone does not establish the codec or XOR mode."""

    def __init__(self, host):
        self.host = host
        self.done = asyncio.Event()
        self.nals = []
        self._types = set()
        self._decoder = H264Depacketizer()
        self._remaining = 4 * 1024 * 1024

    def datagram_received(self, data, addr):
        if self.done.is_set() or addr[0] != self.host or len(data) <= 12:
            return
        if data[0] & 0xF0 != 0x80 or data[1] & 127 != 97:
            return
        offset = payload_offset(data)
        if offset is None or offset >= len(data) or data[offset] & 0x80:
            return
        self._remaining -= len(data)
        if self._remaining < 0:
            self.done.set()
            return
        for nal in self._decoder.push(data[offset:]):
            if len(nal) > 4:
                self.nals.append(nal)
                self._types.add(nal[4] & 31)
        if data[1] & 128 and {7, 8, 5} <= self._types:
            self.done.set()


async def snapshot(host, device_id, local_ip, left, right, timeout):
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(2):
        transport, receiver = await loop.create_datagram_endpoint(
            lambda: SnapshotReceiver(host), local_addr=(local_ip, 0)
        )
    try:
        port = transport.get_extra_info("sockname")[1]
        await monitor_camera(host, device_id, camera_request(left, right, local_ip, port),
                             transport, loop.time() + timeout, asyncio.Event(), receiver.done)
        return receiver.nals if receiver._remaining >= 0 else []
    finally:
        transport.close()
