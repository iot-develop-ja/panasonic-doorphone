"""Experimental IPv4 pairing. No automatic retries or default provisioning backend."""

import asyncio
from dataclasses import dataclass
from ipaddress import IPv4Address
import re
import socket
from typing import Protocol
from uuid import uuid4


class PairingError(Exception):
    """Pairing stopped. Check handset slots before retrying."""


@dataclass(frozen=True, repr=False)
class Identity:
    display_id: str
    certificate: bytes


async def discover(host: str) -> bool:
    """Check pairing status via the base's TCP callback on the local subnet."""
    target = str(IPv4Address(host))
    loop = asyncio.get_running_loop()
    with socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as udp:
        for port in range(60000, 65001):
            try:
                listener.bind(("", port))
            except OSError:
                continue
            break
        else:
            raise PairingError("No discovery port available")
        udp.bind(("", port))
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        listener.listen()
        listener.setblocking(False)
        udp.setblocking(False)
        query = f"tgdect,{port},00:00:00:00:00:00".encode()
        async with asyncio.timeout(5):
            await loop.sock_sendto(udp, query, ("255.255.255.255", 50006))
            while True:
                conn, peer = await loop.sock_accept(listener)
                with conn:
                    if peer[0] != target:
                        continue
                    conn.setblocking(False)
                    data = bytearray()
                    while len(data) < 512 and b"\0" not in data:
                        part = await loop.sock_recv(conn, 512 - len(data))
                        if not part:
                            return False
                        data.extend(part)
                    payload, end, _ = data.partition(b"\0")
                    fields = payload.split(b",")
                    return bool(end and len(fields) == 4 and fields[0] == target.encode()
                                and fields[3] == b"1")


class Backend(Protocol):
    """Implementations must validate responses and redact errors."""

    async def mint(self, app_credentials: bytes) -> Identity: ...
    async def message(self, host: str, mac: str) -> int: ...
    async def start_register(self, host: str, slot: int, mac: str) -> None: ...
    async def login107(self, host: str, sipnum: str, password: str) -> None: ...
    async def bind108(self, host: str, sipnum: str, identity: Identity) -> None: ...


async def register(host: str, base_password: str, *, backend: Backend,
                   app_credentials: bytes) -> str:
    """Run once after explicit approval. Backend owns SIP refresh and cleanup."""
    if not base_password or not app_credentials:
        raise PairingError("Missing credentials")
    if not await discover(host):
        raise PairingError("Base is not pairing")
    mac = uuid4().hex[:12]
    identity = await backend.mint(app_credentials)
    if not re.fullmatch("[0-9]{16}", identity.display_id) or not identity.certificate:
        raise PairingError("Invalid identity")
    sipnum = f"{mac}@{identity.display_id}"
    slot = await backend.message(host, mac)
    if slot not in range(21, 29):
        raise PairingError("Unexpected handset slot")
    await backend.start_register(host, slot, mac)
    await backend.login107(host, sipnum, base_password)
    await backend.bind108(host, sipnum, identity)
    return sipnum
