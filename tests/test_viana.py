import base64
import os

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from custom_components.panasonic_doorphone.viana import (
    IdentityError,
    VianaError,
    VianaListener,
    build_auth,
    decode_kiki,
    detect_ring,
    get_kick_url,
    parse,
)
from custom_components.panasonic_doorphone.viana.identity import AES_IV, RECORD_LEN

RING_ON = (
    '<notice><command>kick</command><kickId>0000000A</kickId><kind>1</kind>'
    '<device><id>0000000000000000</id></device>'
    '<param><key>JSON</key><value><![CDATA[{"request":"notifyState","attr":{"callStateArray":'
    '[{"smartPNo":1,"mainCall":{"deviceName":"door","deviceNo":1,"isRingSetting":true,"ringCounter":1}}]}}]]></value></param>'
    "</notice>"
)
RING_OFF = RING_ON.replace('"isRingSetting":true', '"isRingSetting":false')
OTHER = (
    '<notice><command>kick</command><kickId>0000000B</kickId><kind>1</kind>'
    '<param><key>JSON</key><value><![CDATA[{"request":"notifyState","attr":{"doorState":{}}}]]></value></param></notice>'
)


@pytest.fixture(autouse=True)
def _allow_local_sockets(socket_enabled):
    yield


def make_kiki(key: bytes) -> tuple[bytes, str]:
    record = (b"a1" * 12) + b":" + (b"0f" * 128)
    assert len(record) == RECORD_LEN
    padded = record + bytes(288 - RECORD_LEN)
    ct = Cipher(algorithms.AES(key), modes.CBC(AES_IV)).encryptor().update(padded)
    on_disk = bytes(b ^ 0xFF for b in base64.b64encode(ct))
    return on_disk, base64.b64encode(record).decode()


def test_decode_kiki_round_trip():
    key = os.urandom(32)
    raw, expected = make_kiki(key)
    assert decode_kiki(raw, key) == expected


def test_decode_kiki_wrong_key():
    raw, _ = make_kiki(os.urandom(32))
    with pytest.raises(IdentityError):
        decode_kiki(raw, os.urandom(32))


def test_decode_kiki_rejects_short_key():
    raw, _ = make_kiki(os.urandom(32))
    with pytest.raises(IdentityError):
        decode_kiki(raw, b"short")


def test_build_auth_is_a_basic_auth_request():
    envelope = parse(build_auth("SIG"))
    assert envelope.root == "request"
    assert envelope.command == "auth"


def test_parse_notice_fields():
    envelope = parse(RING_ON)
    assert envelope.root == "notice"
    assert envelope.command == "kick"
    assert envelope.kick_id == 10
    assert envelope.kind == 1
    assert envelope.devices == ["0000000000000000"]
    assert envelope.json["request"] == "notifyState"


@pytest.mark.parametrize(("text", "expected"), [(RING_ON, True), (RING_OFF, False), (OTHER, None)])
def test_detect_ring(text, expected):
    assert detect_ring(parse(text)) is expected


def test_detect_ring_ignores_non_call_frames():
    assert detect_ring(parse("<notice><command>reconnect</command></notice>")) is None


class FakeVianaServer:
    def __init__(self, frames):
        self.frames = frames
        self.received = []
        self.auth_header = None
        self.elb_auth = None
        self._server = None

    async def elb(self, request):
        self.elb_auth = request.headers.get("Authorization")
        url = f"ws://127.0.0.1:{self._server.port}/mcn/ws/kick"
        return web.Response(text=f"<response><url>{url}</url></response>")

    async def ws(self, request):
        self.auth_header = request.headers.get("Authorization")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.received.append(await ws.receive_str())
        for frame in self.frames:
            await ws.send_str(frame)
        await ws.close()
        return ws

    async def __aenter__(self):
        app = web.Application()
        app.router.add_post("/mcn/api/getUrl", self.elb)
        app.router.add_get("/mcn/ws/kick", self.ws)
        self._server = TestServer(app)
        await self._server.start_server()
        return self

    async def __aexit__(self, *exc):
        await self._server.close()

    @property
    def elb_url(self):
        return str(self._server.make_url("/mcn/api/getUrl"))


async def test_listener_authenticates_and_reports_events():
    notices, rings = [], []
    async with FakeVianaServer([RING_ON, RING_ON, OTHER, RING_OFF]) as server:
        async with aiohttp.ClientSession() as session:
            listener = VianaListener(
                session, "SIG", elb_url=server.elb_url, on_notice=notices.append, on_ring=rings.append
            )
            with pytest.raises(VianaError):
                await listener.connect_once(duration=5)
    assert server.elb_auth == "Basic SIG"
    assert server.auth_header == "Basic SIG"
    assert len(server.received) == 1
    assert parse(server.received[0]).command == "auth"
    assert len(notices) == 4
    assert [r.ringing for r in rings] == [True, False]


async def test_listener_stops_after_duration():
    async with FakeVianaServer([]) as server:
        async with aiohttp.ClientSession() as session:
            listener = VianaListener(session, "SIG", elb_url=server.elb_url)
            with pytest.raises(VianaError):
                await listener.connect_once(duration=0.2)


async def test_get_kick_url_rejects_non_websocket_url():
    async def handler(request):
        return web.Response(text="<response><url>https://example.invalid/</url></response>")

    app = web.Application()
    app.router.add_post("/mcn/api/getUrl", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(VianaError):
                await get_kick_url(session, "SIG", elb_url=str(server.make_url("/mcn/api/getUrl")))
    finally:
        await server.close()


async def test_get_kick_url_reports_http_errors():
    async def handler(request):
        return web.Response(status=401, text="no")

    app = web.Application()
    app.router.add_post("/mcn/api/getUrl", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(VianaError):
                await get_kick_url(session, "SIG", elb_url=str(server.make_url("/mcn/api/getUrl")))
    finally:
        await server.close()


def test_parse_result_code_and_tags():
    envelope = parse("<notice><command>auth</command><resultCode>0</resultCode></notice>")
    assert envelope.command == "auth"
    assert envelope.result_code == 0
    assert envelope.tags == ["command", "resultCode"]
