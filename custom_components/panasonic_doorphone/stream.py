"""On-demand still images from the doorphone, over a short monitor call.

The base only streams video to a SIP-registered handset, so the registration is kept up
all the time (it holds no camera). The monitor call is opened only while a picture is
being taken, because the door camera can serve one viewer at a time.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import os
import socket
from fractions import Fraction

from homeassistant.core import HomeAssistant

from .manager import VianaManager
from .viana import MonitorError, MonitorSession, VianaError, calls
from .viana.sip import SipRegistrar

_LOGGER = logging.getLogger(__name__)

SNAPSHOT_TIMEOUT = 12.0
SIP_WAIT = 6.0
NAL_IDR = 5


def local_ip_towards(host: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, 9))
        return sock.getsockname()[0]


def decode_jpeg(nals: list[bytes]) -> bytes | None:
    """First decodable frame of an Annex B H.264 stream as JPEG."""
    import av

    codec = av.CodecContext.create("h264", "r")
    try:
        packets = [*codec.parse(b"".join(nals)), *codec.parse(None)]
        frames = [frame for packet in packets for frame in codec.decode(packet)] + list(codec.decode(None))
    except av.error.FFmpegError:
        return None
    if not frames:
        return None
    frame = frames[0]
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width, encoder.height = frame.width, frame.height
    encoder.pix_fmt = "yuvj420p"
    encoder.time_base = Fraction(1, 25)
    out = encoder.encode(frame.reformat(format="yuvj420p")) + encoder.encode(None)
    return b"".join(bytes(p) for p in out) or None


class MonitorService:
    def __init__(
        self,
        hass: HomeAssistant,
        manager: VianaManager,
        base_ip: str,
        base_viana_id: str,
        terminal: str,
        mac: str,
        door_no: int = 1,
    ) -> None:
        self._hass = hass
        self._manager = manager
        self._base_ip = base_ip
        self._base_id = base_viana_id
        self._terminal = terminal
        self._mac = mac
        self._door_no = door_no
        self._lock = asyncio.Lock()
        self._registrar: SipRegistrar | None = None
        self._local_ip: str | None = None
        self._kick_ids = itertools.count(int.from_bytes(os.urandom(3), "big") << 4)
        self._seq_nos = itertools.count(1)

    @property
    def ready(self) -> bool:
        return self._manager.connected and self._registrar is not None and self._registrar.registered.is_set()

    async def async_start(self) -> None:
        self._local_ip = await self._hass.async_add_executor_job(local_ip_towards, self._base_ip)
        self._registrar = SipRegistrar(self._base_ip, self._terminal, self._mac, self._local_ip)
        await self._registrar.start()

    def async_stop(self) -> None:
        if self._registrar is not None:
            self._registrar.stop()
            self._registrar = None

    async def async_snapshot(self) -> bytes | None:
        """A JPEG from the door camera, or None when it is busy, offline or not ready."""
        if self._lock.locked():
            return None
        async with self._lock:
            if self._registrar is None:
                return None
            try:
                await asyncio.wait_for(self._registrar.registered.wait(), SIP_WAIT)
            except asyncio.TimeoutError:
                _LOGGER.debug("No SIP registration yet; skipping the snapshot")
                return None
            if not self._manager.connected:
                return None
            return await self._capture()

    async def _capture(self) -> bytes | None:
        nals: list[bytes] = []
        got_idr = asyncio.Event()

        def on_nal(nal: bytes) -> None:
            nals.append(nal)
            if len(nals) > 1 and nals[-2][4] & 0x1F == NAL_IDR:
                got_idr.set()

        def on_notice(envelope) -> None:
            session.handle_kick(envelope)
            if envelope.root == "request" and envelope.kick_id is not None:
                self._hass.async_create_task(
                    self._manager.async_send(calls.build_status_ack(envelope.kick_id, self._base_id))
                )

        session = MonitorSession(
            self._manager.async_send,
            self._base_id,
            self._local_ip,
            on_nal,
            door_no=self._door_no,
            kick_ids=self._kick_ids,
            seq_nos=self._seq_nos,
        )
        remove = self._manager.add_notice_handler(on_notice)
        try:
            await session.start()
            await asyncio.wait_for(got_idr.wait(), SNAPSHOT_TIMEOUT)
        except (MonitorError, VianaError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Snapshot failed: %s", err)
            return None
        finally:
            remove()
            try:
                await session.stop()
            except VianaError:
                pass
        return await self._hass.async_add_executor_job(decode_jpeg, list(nals))
