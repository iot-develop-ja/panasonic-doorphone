"""Listen-only client for the VIANA kick channel.

It resolves the per-account WebSocket URL, connects, authenticates and then only
receives notices. It never sends anything except the authentication request.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import aiohttp

from .kick import KickEnvelope, KickError, build_auth, detect_ring, parse

_LOGGER = logging.getLogger(__name__)

ELB_URL = "https://mcn.s2.vianaaws.jp/mcn/api/getUrl"
_ELB_BODY = "<request>\r\n</request>\r\n"
_BACKOFF_START = 2.0
_BACKOFF_MAX = 60.0


class VianaError(Exception):
    pass


@dataclass(frozen=True)
class RingEvent:
    ringing: bool


Handler = Callable[[KickEnvelope], Awaitable[None] | None]
RingHandler = Callable[[RingEvent], Awaitable[None] | None]
ConnectionHandler = Callable[[bool], Awaitable[None] | None]


async def get_kick_url(
    session: aiohttp.ClientSession,
    signature_device_id: str,
    *,
    elb_url: str = ELB_URL,
    ssl_context: ssl.SSLContext | None = None,
) -> str:
    headers = {"Authorization": f"Basic {signature_device_id}", "Content-Type": "text/xml"}
    try:
        async with session.post(
            elb_url, data=_ELB_BODY, headers=headers, ssl=ssl_context if ssl_context is not None else True, timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            body = await resp.text()
            if resp.status != 200:
                raise VianaError(f"getUrl returned HTTP {resp.status}")
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise VianaError(f"getUrl failed: {err}") from err
    try:
        url = (ET.fromstring(body).findtext("url") or "").strip()
    except ET.ParseError as err:
        raise VianaError("getUrl returned invalid XML") from err
    if not url.startswith(("wss://", "ws://")):
        raise VianaError("getUrl did not return a WebSocket URL")
    return url


class VianaListener:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        signature_device_id: str,
        *,
        ssl_context: ssl.SSLContext | None = None,
        elb_url: str = ELB_URL,
        on_notice: Handler | None = None,
        on_ring: RingHandler | None = None,
        on_connection: ConnectionHandler | None = None,
        heartbeat: float = 25.0,
    ) -> None:
        self._session = session
        self._sig = signature_device_id
        self._ssl = ssl_context
        self._elb_url = elb_url
        self._on_notice = on_notice
        self._on_ring = on_ring
        self._on_connection = on_connection
        self._heartbeat = heartbeat
        self._last_ring: bool | None = None
        self.connected = asyncio.Event()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._notice_handlers: list[Handler] = []

    def add_notice_handler(self, handler: Handler) -> Callable[[], None]:
        self._notice_handlers.append(handler)

        def remove() -> None:
            if handler in self._notice_handlers:
                self._notice_handlers.remove(handler)

        return remove

    async def send(self, text: str) -> None:
        if self._ws is None or self._ws.closed:
            raise VianaError("the kick channel is not connected")
        await self._ws.send_str(text)

    async def _call(self, handler: Handler | RingHandler | None, arg) -> None:
        if handler is None:
            return
        result = handler(arg)
        if asyncio.iscoroutine(result):
            await result

    async def connect_once(self, kick_url: str | None = None, *, duration: float | None = None) -> None:
        url = kick_url or await get_kick_url(
            self._session, self._sig, elb_url=self._elb_url, ssl_context=self._ssl
        )
        headers = {"Authorization": f"Basic {self._sig}"}
        try:
            ws = await self._session.ws_connect(
                url, headers=headers, ssl=self._ssl if self._ssl is not None else True, heartbeat=self._heartbeat, timeout=aiohttp.ClientWSTimeout(ws_close=10)
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise VianaError(f"WebSocket connect failed: {err}") from err
        try:
            await ws.send_str(build_auth(self._sig))
            self._ws = ws
            self._last_ring = None
            self.connected.set()
            await self._call(self._on_connection, True)
            try:
                async with asyncio.timeout(duration):
                    async for msg in ws:
                        if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                            text = msg.data if isinstance(msg.data, str) else msg.data.decode("utf-8", "replace")
                            await self._handle(text)
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            raise VianaError("kick channel error")
            except TimeoutError:
                return
            raise VianaError("kick channel closed by the server")
        finally:
            self._ws = None
            self.connected.clear()
            await ws.close()
            await self._call(self._on_connection, False)

    async def _handle(self, text: str) -> None:
        try:
            envelope = parse(text)
        except KickError:
            _LOGGER.debug("Ignoring an unparseable kick frame")
            return
        await self._call(self._on_notice, envelope)
        for handler in list(self._notice_handlers):
            await self._call(handler, envelope)
        ringing = detect_ring(envelope)
        if ringing is not None and ringing != self._last_ring:
            self._last_ring = ringing
            await self._call(self._on_ring, RingEvent(ringing))

    async def run_forever(self) -> None:
        backoff = _BACKOFF_START
        while True:
            try:
                await self.connect_once()
                backoff = _BACKOFF_START
            except VianaError as err:
                _LOGGER.warning("Kick channel: %s; retrying in %.0fs", err, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)
