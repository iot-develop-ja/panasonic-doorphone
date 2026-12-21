"""Receive the video the base pushes to a handset when the doorbell rings.

The ring arrives over the cloud kick channel with an SDP that carries the base's video port
and per-call keys. The handset only has to acknowledge it and send the RTP keepalive to that
port; the base then streams to the handset on its own, so no monitor slot is used.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from . import media
from .kick import KickEnvelope
from .rtp_session import MediaReceiver
from .sdp import SdpError, parse as parse_sdp

_LOGGER = logging.getLogger(__name__)

MAX_SECONDS = 40.0
IDLE_SECONDS = 4.0
EndpointFactory = Callable[[Callable[[], MediaReceiver]], Awaitable[tuple[Any, MediaReceiver]]]


async def _default_endpoint(factory: Callable[[], MediaReceiver]) -> tuple[Any, MediaReceiver]:
    loop = asyncio.get_running_loop()
    return await loop.create_datagram_endpoint(factory, local_addr=("0.0.0.0", 0))


def is_door_ring(envelope: KickEnvelope) -> bool:
    """True when the notice says a door unit is ringing (not a motion event of a sensor camera)."""
    payload = envelope.json
    calls = ((payload or {}).get("attr") or {}).get("callStateArray")
    if not isinstance(calls, list):
        return False
    for call in calls:
        main = call.get("mainCall") if isinstance(call, dict) else None
        if isinstance(main, dict) and main.get("deviceName") == "door" and main.get("isRingSetting") is True:
            return True
    return False


class RingRecorder:
    """Collects the H.264 NAL units of one ringing call; ``on_done`` gets them when it ends."""

    def __init__(
        self,
        on_done: Callable[[list[bytes]], Awaitable[None] | None],
        *,
        max_seconds: float = MAX_SECONDS,
        idle_seconds: float = IDLE_SECONDS,
        endpoint_factory: EndpointFactory = _default_endpoint,
        accept: Callable[[KickEnvelope], bool] = lambda envelope: True,
    ) -> None:
        self._accept = accept
        self._on_done = on_done
        self._max = max_seconds
        self._idle = idle_seconds
        self._endpoint = endpoint_factory
        self._task: asyncio.Task | None = None
        self.video: MediaReceiver | None = None

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def handle_kick(self, envelope: KickEnvelope) -> bool:
        """True when the envelope carried a usable video offer and a recording started."""
        text = envelope.params.get("SDP")
        if not text or self.active or not self._accept(envelope):
            return False
        try:
            sdp = parse_sdp(text)
        except SdpError:
            return False
        video = sdp.video
        if sdp.connection_ip is None or video is None or None in (video.xor_data, video.xor_auth_a, video.xor_auth_b):
            return False
        self._task = asyncio.get_running_loop().create_task(self._run(sdp.connection_ip, video))
        return True

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self, ip: str, section) -> None:
        nals: list[bytes] = []
        depacketizer = media.H264Depacketizer()

        def on_payload(payload: bytes) -> None:
            nals.extend(depacketizer.push(payload))

        transport, receiver = await self._endpoint(lambda: MediaReceiver("video", 97, on_payload))
        self.video = receiver
        try:
            receiver.configure(
                (ip, section.port),
                section.xor_data,
                section.xor_auth_a,
                section.xor_auth_b,
                section.pairing_id if section.pairing_id is not None else media.KEEPALIVE_SSRC,
            )
            started = last = time.monotonic()
            seen = 0
            while True:
                await asyncio.sleep(0.25)
                now = time.monotonic()
                if receiver.media_packets != seen:
                    seen, last = receiver.media_packets, now
                if now - started >= self._max or now - last >= self._idle:
                    break
        finally:
            receiver.close()
            transport.close()
        if nals:
            result = self._on_done(nals)
            if asyncio.iscoroutine(result):
                await result
