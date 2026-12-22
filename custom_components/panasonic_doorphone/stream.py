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
from datetime import datetime
from pathlib import Path

from homeassistant.core import HomeAssistant

from .manager import VianaManager
from .viana.clips import first_frame_jpeg, save_clip
from .viana.ring import RingRecorder, is_door_ring
from .viana import MonitorError, MonitorSession, VianaError, calls
from .viana import wcam
from .viana.sip import SipRegistrar

_LOGGER = logging.getLogger(__name__)

SNAPSHOT_TIMEOUT = 12.0
SIP_WAIT = 6.0
NAL_IDR = 5
KEEP_CLIPS = 5


def local_ip_towards(host: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, 9))
        return sock.getsockname()[0]


def decode_jpeg(nals: list[bytes], top_left_quarter: bool = False) -> bytes | None:
    return first_frame_jpeg(nals, top_left_quarter)


class MonitorService:
    def __init__(
        self,
        hass: HomeAssistant,
        manager: VianaManager,
        base_ip: str,
        base_viana_id: str,
        terminal: str,
        mac: str,
        clip_dir: Path | None = None,
        door_no: int = 1,
        device_id: str | None = None,
    ) -> None:
        self._hass = hass
        self._manager = manager
        self._base_ip = base_ip
        self._base_id = base_viana_id
        self._terminal = terminal
        self._mac = mac
        self._device_id = device_id
        self._door_no = door_no
        self._lock = asyncio.Lock()
        self._registrar: SipRegistrar | None = None
        self._local_ip: str | None = None
        self._kick_ids = itertools.count(int.from_bytes(os.urandom(3), "big") << 4)
        self._seq_nos = itertools.count(1)
        self._clip_dir = clip_dir
        self._recorder = RingRecorder(self._on_clip, accept=is_door_ring)
        self._remove_handler = None
        self.last_image: bytes | None = None
        self.last_clip: Path | None = None

    @property
    def ready(self) -> bool:
        return self._manager.connected and self._registrar is not None and self._registrar.registered.is_set()

    async def async_start(self) -> None:
        self._local_ip = await self._hass.async_add_executor_job(local_ip_towards, self._base_ip)
        self._registrar = SipRegistrar(self._base_ip, self._terminal, self._mac, self._local_ip)
        await self._registrar.start()
        self._remove_handler = self._manager.add_notice_handler(self._on_notice)

    async def async_stop(self) -> None:
        if self._remove_handler is not None:
            self._remove_handler()
            self._remove_handler = None
        await self._recorder.stop()
        if self._registrar is not None:
            self._registrar.stop()
            self._registrar = None

    def _on_notice(self, envelope) -> None:
        if self._lock.locked() or self._clip_dir is None:
            return
        self._recorder.handle_kick(envelope)

    async def _on_clip(self, nals: list[bytes]) -> None:
        _LOGGER.info("Ring video received: %d NAL units", len(nals))
        stem = datetime.now().strftime("ring-%Y%m%d-%H%M%S")
        mp4, jpeg = await self._hass.async_add_executor_job(save_clip, nals, self._clip_dir, stem, KEEP_CLIPS)
        if jpeg is not None:
            self.last_image = jpeg
        self.last_clip = mp4
        self._manager.publish("clip")
        _LOGGER.info("Saved a ring clip to %s (%d NAL units, clip %s)", self._clip_dir, len(nals), "ok" if mp4 else "failed")

    async def async_snapshot(self, device_name: str = "door", device_no: int | None = None) -> bytes | None:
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
            if device_name == "wcam":
                return await self._wireless_snapshot(device_no or 1)
            return await self._capture(device_name, device_no or self._door_no)

    async def _wireless_snapshot(self, number: int) -> bytes | None:
        if not self._device_id or not self._local_ip:
            return None
        # Allow the SIP NOTIFY exchange before opening HTTPS.
        await asyncio.sleep(1)
        if not self.ready:
            return None
        # Keep the tool’s two-camera layout, with the requested device on the left.
        try:
            nals = await wcam.snapshot(
                self._base_ip, self._device_id, self._local_ip, number,
                2 if number == 1 else 1, SNAPSHOT_TIMEOUT,
            )
        except (OSError, EOFError, RuntimeError, ValueError, IndexError) as err:
            _LOGGER.debug("Wireless snapshot failed (%s)", type(err).__name__)
            return None
        return await self._hass.async_add_executor_job(decode_jpeg, nals, True) if nals else None

    async def _capture(self, device_name: str, device_no: int) -> bytes | None:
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
            door_no=device_no,
            device_name=device_name,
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
