"""Send-capable wrapper around the authenticated VIANA kick WebSocket.

``VianaListener`` only listens. A monitor session also has to send kicks and see the base's
answers, so this keeps one open WebSocket, parses inbound frames and lets callers wait
for a specific envelope.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Callable
from typing import Any

import aiohttp

from .client import VianaError, get_kick_url
from .kick import KickEnvelope, KickError, build_auth, parse

_LOGGER = logging.getLogger(__name__)

Handler = Callable[[KickEnvelope], None]


class KickChannel:
    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._handlers: list[Handler] = []
        self._waiters: list[tuple[Callable[[KickEnvelope], bool], asyncio.Future[KickEnvelope]]] = []
        self._task: asyncio.Task[None] | None = None
        self.closed = asyncio.Event()

    @classmethod
    async def open(
        cls,
        session: aiohttp.ClientSession,
        signature_device_id: str,
        *,
        ssl_context: ssl.SSLContext | None = None,
        heartbeat: float = 25.0,
    ) -> "KickChannel":
        url = await get_kick_url(session, signature_device_id, ssl_context=ssl_context)
        try:
            ws = await session.ws_connect(
                url,
                headers={"Authorization": f"Basic {signature_device_id}"},
                ssl=ssl_context if ssl_context is not None else True,
                heartbeat=heartbeat,
                timeout=aiohttp.ClientWSTimeout(ws_close=10),
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise VianaError(f"WebSocket connect failed: {err}") from err
        channel = cls(ws)
        channel.start()
        await channel.send(build_auth(signature_device_id))
        return channel

    def add_handler(self, handler: Handler) -> None:
        self._handlers.append(handler)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._read())

    async def _read(self) -> None:
        try:
            async for msg in self._ws:
                if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    if msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                        break
                    continue
                text = msg.data if isinstance(msg.data, str) else msg.data.decode("utf-8", "replace")
                try:
                    envelope = parse(text)
                except KickError:
                    _LOGGER.debug("Ignoring an unparseable kick frame")
                    continue
                self._dispatch(envelope)
        finally:
            self.closed.set()
            for _, future in self._waiters:
                if not future.done():
                    future.cancel()
            self._waiters.clear()

    def _dispatch(self, envelope: KickEnvelope) -> None:
        for handler in list(self._handlers):
            try:
                handler(envelope)
            except Exception:  # a broken handler must not stop the reader
                _LOGGER.exception("Kick handler failed")
        for entry in list(self._waiters):
            predicate, future = entry
            if not future.done() and predicate(envelope):
                future.set_result(envelope)
                self._waiters.remove(entry)

    async def send(self, text: str) -> None:
        await self._ws.send_str(text)

    async def wait_for(self, predicate: Callable[[KickEnvelope], bool], timeout: float) -> KickEnvelope | None:
        """The next inbound envelope matching ``predicate``, or None on timeout."""
        future: asyncio.Future[KickEnvelope] = asyncio.get_running_loop().create_future()
        entry = (predicate, future)
        self._waiters.append(entry)
        try:
            return await asyncio.wait_for(future, timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return None
        finally:
            if entry in self._waiters:
                self._waiters.remove(entry)

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self._ws.close()
