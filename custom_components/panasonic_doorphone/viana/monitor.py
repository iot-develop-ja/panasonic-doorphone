"""One monitor session: ask the base to stream, receive its video and audio over UDP.

Nothing here talks to the network on its own. The kick sender and the UDP endpoint
factory are injected, so the whole flow can be tested with fakes. Wiring it to the
live kick WebSocket is a separate step.
"""
from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from typing import Any

from . import calls, media
from .kick import KickEnvelope
from .rtp_session import MediaReceiver
from .sdp import build_phone_offer

CONNECT_TIMEOUT = 15.0

SendKick = Callable[[str], Awaitable[None]]
EndpointFactory = Callable[[Callable[[], MediaReceiver]], Awaitable[tuple[Any, MediaReceiver]]]


class MonitorError(Exception):
    pass


async def _default_endpoint(factory: Callable[[], MediaReceiver]) -> tuple[Any, MediaReceiver]:
    loop = asyncio.get_running_loop()
    return await loop.create_datagram_endpoint(factory, local_addr=("0.0.0.0", 0))


def _local_port(transport: Any) -> int:
    return transport.get_extra_info("sockname")[1]


class MonitorSession:
    def __init__(
        self,
        send_kick: SendKick,
        base_viana_id: str,
        local_ip: str,
        on_video_nal: Callable[[bytes], None],
        on_audio_payload: Callable[[bytes], None] | None = None,
        door_no: int = 1,
        device_name: str = "door",
        endpoint_factory: EndpointFactory = _default_endpoint,
        kick_ids: "itertools.count[int] | None" = None,
        seq_nos: "itertools.count[int] | None" = None,
        connect_timeout: float = CONNECT_TIMEOUT,
    ) -> None:
        self._send_kick = send_kick
        self._base_id = base_viana_id
        self._local_ip = local_ip
        self._door_no = door_no
        self._device_name = device_name
        self._endpoint = endpoint_factory
        self._kick_ids = kick_ids or itertools.count(1)
        self._seq_nos = seq_nos or itertools.count(1)
        self._timeout = connect_timeout
        self._on_audio = on_audio_payload
        self._depacketizer = media.H264Depacketizer()
        self._on_video_nal = on_video_nal
        self._response: asyncio.Future[calls.ConnectResponse] | None = None
        self._seq_no: int | None = None
        self._transports: list[Any] = []
        self.audio: MediaReceiver | None = None
        self.video: MediaReceiver | None = None
        self.active = False
        self.last_sdp = None

    def _video_payload(self, payload: bytes) -> None:
        for nal in self._depacketizer.push(payload):
            self._on_video_nal(nal)

    def _audio_payload(self, payload: bytes) -> None:
        if self._on_audio is not None:
            self._on_audio(payload)

    def handle_kick(self, envelope: KickEnvelope) -> None:
        """Feed every inbound kick envelope here; the connect response resolves start()."""
        response = calls.parse_connect_response(envelope)
        if response is None or self._response is None or self._response.done():
            return
        if response.seq_no is not None and response.seq_no != self._seq_no:
            return
        self._response.set_result(response)

    async def start(self) -> None:
        if self.active:
            raise MonitorError("already running")
        loop = asyncio.get_running_loop()
        audio_transport, self.audio = await self._endpoint(lambda: MediaReceiver("audio", 8, self._audio_payload))
        self._transports.append(audio_transport)
        video_transport, self.video = await self._endpoint(lambda: MediaReceiver("video", 97, self._video_payload))
        self._transports.append(video_transport)

        self._seq_no = next(self._seq_nos)
        self._response = loop.create_future()
        offer = build_phone_offer(self._local_ip, _local_port(audio_transport), _local_port(video_transport))
        try:
            await self._send_kick(
                calls.build_monitor_connect(
                    next(self._kick_ids), self._base_id, self._seq_no, self._door_no, offer, self._device_name
                )
            )
            try:
                response = await asyncio.wait_for(self._response, self._timeout)
            except asyncio.TimeoutError as err:
                raise MonitorError("the base did not answer the connect request") from err
            if not response.accepted:
                raise MonitorError(f"the base rejected the connect request (reason {response.reason})")
            self._configure(response)
        except BaseException:
            self._close_transports()
            raise
        self.active = True

    def _configure(self, response: calls.ConnectResponse) -> None:
        sdp = response.sdp
        self.last_sdp = sdp
        if sdp is None or sdp.connection_ip is None or sdp.audio is None or sdp.video is None:
            raise MonitorError("the base answer has no usable media description")
        for section, receiver in ((sdp.audio, self.audio), (sdp.video, self.video)):
            if None in (section.xor_data, section.xor_auth_a, section.xor_auth_b):
                raise MonitorError(f"the base answer has no {section.kind} keys")
            assert receiver is not None
            receiver.configure(
                (sdp.connection_ip, section.port),
                section.xor_data,
                section.xor_auth_a,
                section.xor_auth_b,
                section.pairing_id if section.pairing_id is not None else media.KEEPALIVE_SSRC,
            )

    async def stop(self) -> None:
        was_active = self.active
        self.active = False
        self._close_transports()
        if was_active:
            await self._send_kick(calls.build_disconnect(next(self._kick_ids), self._base_id, next(self._seq_nos)))

    def _close_transports(self) -> None:
        for receiver in (self.audio, self.video):
            if receiver is not None:
                receiver.close()
        for transport in self._transports:
            transport.close()
        self._transports.clear()

    async def start_talk(self) -> None:
        """Switch the running monitor call to a talk call (the official app's mic button)."""
        if not self.active:
            raise MonitorError("not running")
        await self._send_kick(
            calls.build_connect_change(
                next(self._kick_ids), self._base_id, next(self._seq_nos), self._door_no, self._device_name
            )
        )

    def send_audio(self, pcma_payload: bytes) -> bool:
        """Send one 20 ms PCMA frame (160 bytes) to the base; used to talk through the intercom."""
        return self.audio is not None and self.audio.send_payload(pcma_payload, 160)
