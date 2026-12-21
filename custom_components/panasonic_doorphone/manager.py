from __future__ import annotations

import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send

from .const import DOMAIN
from .viana import RingEvent, VianaError, VianaListener, active_calls, build_ssl_context

_LOGGER = logging.getLogger(__name__)

BACKOFF_START = 2.0
BACKOFF_MAX = 300.0


async def _sleep(delay: float) -> None:
    await asyncio.sleep(delay)


class VianaManager:
    """Keeps the cloud kick channel open and publishes doorbell state."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, signature: str) -> None:
        self._hass = hass
        self._entry = entry
        self._signature = signature
        self._task: asyncio.Task | None = None
        self.ringing = False
        self.motion: set[tuple[str, int]] = set()
        self.connected = False
        self._had_connection = False
        self._listener: VianaListener | None = None
        self._pending_handlers: list = []

    @property
    def signal(self) -> str:
        return f"{DOMAIN}_viana_{self._entry.entry_id}"

    def async_subscribe(self, callback) -> callable:
        return async_dispatcher_connect(self._hass, self.signal, callback)

    async def async_send(self, text: str) -> None:
        if self._listener is None:
            raise VianaError("the doorbell channel is not running")
        await self._listener.send(text)

    def add_notice_handler(self, handler) -> callable:
        """Receive every inbound kick envelope; used by the monitor calls."""
        self._pending_handlers.append(handler)

        def remove() -> None:
            if handler in self._pending_handlers:
                self._pending_handlers.remove(handler)

        return remove

    def _on_notice(self, envelope) -> None:
        calls = active_calls(envelope)
        if calls is not None and calls != self.motion:
            self.motion = calls
            self._publish("motion")
        for handler in list(self._pending_handlers):
            handler(envelope)

    def async_start(self) -> None:
        self._task = self._entry.async_create_background_task(self._hass, self._run(), f"{DOMAIN} kick channel")

    async def async_stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def publish(self, kind: str) -> None:
        self._publish(kind)

    def _publish(self, kind: str) -> None:
        async_dispatcher_send(self._hass, self.signal, kind)

    def _on_connection(self, connected: bool) -> None:
        self._had_connection = self._had_connection or connected
        if self.connected != connected:
            self.connected = connected
            if not connected:
                self.ringing = False
                self.motion = set()
            self._publish("connection")

    def _on_ring(self, event: RingEvent) -> None:
        self.ringing = event.ringing
        self._publish("ring" if event.ringing else "ring_end")

    async def _run(self) -> None:
        ssl_context = await self._hass.async_add_executor_job(build_ssl_context)
        listener = VianaListener(
            async_get_clientsession(self._hass),
            self._signature,
            ssl_context=ssl_context,
            on_ring=self._on_ring,
            on_notice=self._on_notice,
            on_connection=self._on_connection,
        )
        self._listener = listener
        backoff = BACKOFF_START
        while True:
            self._had_connection = False
            try:
                await listener.connect_once()
            except VianaError as err:
                _LOGGER.warning("Doorbell channel: %s; retrying in %.0fs", err, backoff)
            except asyncio.CancelledError:
                self._on_connection(False)
                raise
            except Exception:
                _LOGGER.exception("Unexpected error on the doorbell channel; retrying in %.0fs", backoff)
            self._on_connection(False)
            if self._had_connection:
                backoff = BACKOFF_START
            await _sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)
