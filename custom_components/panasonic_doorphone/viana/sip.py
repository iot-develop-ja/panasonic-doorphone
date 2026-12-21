"""SIP registration of the handset on the base unit (UDP 5060).

The base only streams video to a terminal that is registered over SIP: the official app
sends a Digest MD5 REGISTER (realm PSNPhoneSystem, Expires 30) every 15 s and answers the
base's NOTIFY messages. Password is md5(pseudo MAC, 12 lowercase hex).hexdigest().upper().
Protocol layout follows jethac/panasonic-doorphone-connect (MIT), see NOTICE.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re

_LOGGER = logging.getLogger(__name__)

REGISTER_INTERVAL = 15.0
EXPIRES = 30
USER_AGENT = "Panasonic_DoorphoneConnect/6.8"


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def password_for(mac: str) -> str:
    return _md5(mac.lower()).upper()


def parse_challenge(text: str) -> dict[str, str] | None:
    match = re.search(r"WWW-Authenticate:\s*Digest\s+([^\r\n]+)", text, re.IGNORECASE)
    if not match:
        return None
    return {key.lower(): value.strip('"') for key, value in re.findall(r'(\w+)=("[^"]*"|[^,\s]+)', match.group(1))}


class SipRegistrar(asyncio.DatagramProtocol):
    def __init__(self, base_ip: str, terminal: str, mac: str, local_ip: str, port: int = 5060) -> None:
        self._base = (base_ip, port)
        self._terminal = terminal
        self._password = password_for(mac)
        self._local_ip = local_ip
        self._transport: asyncio.DatagramTransport | None = None
        self._local_port = 0
        self._cseq = 0
        self._call_id = f"{os.urandom(4).hex()}-{os.urandom(16).hex()}@[{local_ip}]"
        self._tag = str(int.from_bytes(os.urandom(4), "big"))
        self._challenge: dict[str, str] | None = None
        self._nc = 0
        self._task: asyncio.Task | None = None
        self.registered = asyncio.Event()
        self.notifies = 0

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=(self._local_ip, 0))
        self._local_port = self._transport.get_extra_info("sockname")[1]
        self._task = loop.create_task(self._loop())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        self.registered.clear()

    async def _loop(self) -> None:
        while True:
            self._send_register()
            await asyncio.sleep(REGISTER_INTERVAL)

    def _authorization(self, uri: str) -> str | None:
        ch = self._challenge
        if not ch:
            return None
        self._nc += 1
        nc = f"{self._nc:08x}"
        cnonce = os.urandom(4).hex()
        ha1 = _md5(f"{self._terminal}:{ch['realm']}:{self._password}")
        ha2 = _md5(f"REGISTER:{uri}")
        response = _md5(f"{ha1}:{ch['nonce']}:{nc}:{cnonce}:auth:{ha2}")
        return (
            f'Digest realm="{ch["realm"]}", nonce="{ch["nonce"]}", algorithm=MD5, qop=auth, cnonce="{cnonce}", '
            f'nc={nc}, uri="{uri}", username="{self._terminal}", response="{response}"'
        )

    def _send_register(self) -> None:
        if self._transport is None:
            return
        self._cseq += 1
        host = self._base[0]
        uri = f"sip:{host};transport=udp"
        lines = [
            f"REGISTER {uri} SIP/2.0",
            f"Via: SIP/2.0/UDP {self._local_ip}:{self._local_port};branch=z9hG4bK{os.urandom(4).hex()}",
            "Max-Forwards: 70",
            f"To: <sip:{self._terminal}@{host}>",
            f"From: <sip:{self._terminal}@{host}>;tag={self._tag}",
            f"Call-ID: {self._call_id}",
            f"CSeq: {self._cseq} REGISTER",
            f"Contact: <sip:{self._terminal}@{self._local_ip}:{self._local_port}>",
            f"Expires: {EXPIRES}",
        ]
        auth = self._authorization(uri)
        if auth:
            lines.append(f"Authorization: {auth}")
        lines += ["Allow: INVITE,ACK,CANCEL,BYE,INFO,MESSAGE,NOTIFY,UPDATE", f"User-Agent: {USER_AGENT}", "Content-Length: 0", "", ""]
        self._transport.sendto("\r\n".join(lines).encode(), self._base)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        text = data.decode(errors="replace")
        first = text.split("\r\n", 1)[0]
        if first.startswith("SIP/2.0 401") or first.startswith("SIP/2.0 407"):
            challenge = parse_challenge(text)
            if challenge and challenge.get("nonce"):
                self._challenge = challenge
                self._nc = 0
                self._send_register()
        elif first.startswith("SIP/2.0 200") and "REGISTER" in text.split("CSeq:", 1)[-1].split("\r\n", 1)[0]:
            self.registered.set()
        elif first.startswith("NOTIFY"):
            self.notifies += 1
            self._answer(text, "200 OK")
        elif first.startswith(("MESSAGE", "OPTIONS", "INFO")):
            self._answer(text, "200 OK")

    def _answer(self, request: str, status: str) -> None:
        if self._transport is None:
            return
        keep = []
        for header in ("Via", "To", "From", "Call-ID", "CSeq"):
            match = re.search(rf"^{header}:[^\r\n]*", request, re.MULTILINE | re.IGNORECASE)
            if match:
                keep.append(match.group(0))
        self._transport.sendto(("\r\n".join([f"SIP/2.0 {status}", *keep, "Content-Length: 0", "", ""])).encode(), self._base)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("SIP UDP error: %s", exc)
