"""asyncio UDP receiver/sender for one RTP stream of a monitor session.

The base only starts sending media after the handset sends a 12-byte RTP-header-only
keepalive from the same socket, repeated about every 500 ms. It then sends a 56-byte
challenge that must be answered; media packets carry the repeating-XOR layer.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from . import media

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_INTERVAL = 0.5


class MediaReceiver(asyncio.DatagramProtocol):
    def __init__(self, label: str, payload_type: int, on_payload: Callable[[bytes], None]) -> None:
        self.label = label
        self.payload_type = payload_type
        self._on_payload = on_payload
        self._transport: asyncio.DatagramTransport | None = None
        self._base_addr: tuple[str, int] | None = None
        self._xor_data: bytes | None = None
        self._auth: tuple[bytes, bytes] | None = None
        self._keepalive_handle: asyncio.TimerHandle | None = None
        self._sender: media.RtpSender | None = None
        self._keepalive = media.build_keepalive(payload_type)
        self.keepalive_interval = KEEPALIVE_INTERVAL
        self.media_packets = 0
        self.challenges = 0
        self.raw_datagrams = 0
        self.errors: list[str] = []
        self.foreign_datagrams = 0
        self.sizes: dict[int, int] = {}
        self.sources: set[tuple[str, int]] = set()

    # -- asyncio protocol ---------------------------------------------------------
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def connection_lost(self, exc: Exception | None) -> None:
        self._cancel_keepalive()
        self._transport = None

    def error_received(self, exc: Exception) -> None:
        self.errors.append(type(exc).__name__)
        _LOGGER.debug("%s UDP error: %s", self.label, exc)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.raw_datagrams += 1
        self.sources.add(addr)
        self.sizes[len(data)] = self.sizes.get(len(data), 0) + 1
        if self._base_addr is None or self._xor_data is None or self._auth is None:
            return
        if addr[0] != self._base_addr[0]:
            self.foreign_datagrams += 1
            return
        if media.is_challenge(data):
            self.challenges += 1
            self._send(media.build_challenge_response(data, *self._auth))
            return
        packet = media.xor_payload(data, self._xor_data)
        offset = media.payload_offset(packet)
        if offset is None:
            return
        self.media_packets += 1
        self._on_payload(packet[offset:])

    # -- control ------------------------------------------------------------------
    def configure(
        self,
        base_addr: tuple[str, int],
        xor_data: bytes,
        auth_a: bytes,
        auth_b: bytes,
        ssrc: int = media.KEEPALIVE_SSRC,
    ) -> None:
        """Set the per-call keys and start the keepalive."""
        self._base_addr = base_addr
        self._xor_data = xor_data
        self._auth = (auth_a, auth_b)
        self._sender = media.RtpSender(self.payload_type, ssrc, 0x80 | media.HANDSET_MARK)
        self._keepalive = media.build_keepalive(self.payload_type, ssrc)
        self._send_keepalive()

    def close(self) -> None:
        self._cancel_keepalive()
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def send_payload(self, payload: bytes, timestamp_step: int) -> bool:
        """Send one outbound RTP payload (for example 160 bytes of PCMA) to the base."""
        if self._sender is None or self._xor_data is None:
            return False
        packet = self._sender.build(payload, timestamp_step)
        return self._send(media.xor_payload(packet, self._xor_data))

    # -- internals ----------------------------------------------------------------
    def _send(self, data: bytes) -> bool:
        if self._transport is None or self._base_addr is None:
            return False
        self._transport.sendto(data, self._base_addr)
        return True

    def _send_keepalive(self) -> None:
        self._send(self._keepalive)
        if self._transport is not None:
            loop = asyncio.get_running_loop()
            self._keepalive_handle = loop.call_later(self.keepalive_interval, self._send_keepalive)

    def _cancel_keepalive(self) -> None:
        if self._keepalive_handle is not None:
            self._keepalive_handle.cancel()
            self._keepalive_handle = None
