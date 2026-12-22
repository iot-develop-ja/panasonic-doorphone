import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components import camera
from homeassistant.helpers import entity_registry as er

from custom_components.panasonic_doorphone import stream
from custom_components.panasonic_doorphone.const import (
    CONF_BASE_VIANA_ID, CONF_SIP_TERMINAL, CONF_WIRELESS_CAMERAS, DOMAIN,
)
from custom_components.panasonic_doorphone.viana import wcam

from .test_camera import h264_nals, make_camera_entry
from .test_doorbell import fake_listener, setup  # noqa: F401


def test_identity_and_request():
    cert = SimpleNamespace(serial_number=int.from_bytes(b"x" * 16, "big"))
    assert wcam.sipnum("dummy", cert) == "dummy@" + "x" * 16
    assert wcam.camera_request(2, 1, "local", 5555) == {
        "leftDeviceNo": 2, "rightDeviceNo": 1, "IPAddress": "local",
        "videoPort": 5555, "soundPort": -1, "isMultiCamera": True,
        "dispKind": 4, "isStopRecord": False, "enableFunctionsCamera": 1,
    }


async def test_monitor():
    done, started = asyncio.Event(), asyncio.Event()
    transport = Mock()
    codes = []

    async def post(conn, identity, cgi, code, data):
        codes.append(code)
        if len(codes) == 3:
            return {"result": 1}
        if code == 348 and "confirm" in cgi:
            done.set()
        return {"result": 0, "data": {"videoPort": "5000"}}

    with patch.object(wcam, "post", post), patch.object(asyncio, "sleep", AsyncMock()):
        await wcam.monitor_camera("base", "dummy", {}, transport,
                                  asyncio.get_running_loop().time() + 2, started, done)
    assert codes == [1001, 347, 347, 347, 348, 348, 303]
    assert started.is_set()
    transport.sendto.assert_called_once_with(wcam.build_keepalive(97, ssrc=0), ("base", 5000))


async def test_invalid_port_stops():
    post = AsyncMock(return_value={"result": 0, "data": {"videoPort": 0}})
    started = asyncio.Event()
    with patch.object(wcam, "post", post), pytest.raises(ValueError):
        await wcam.monitor_camera("base", "dummy", {}, Mock(),
                                  asyncio.get_running_loop().time() + 2, started, asyncio.Event())
    assert not started.is_set()
    assert post.await_args.args[3] == 303


def test_plain_h264_candidate():
    receiver = wcam.SnapshotReceiver("base")
    stream_bytes = b"".join(h264_nals()).replace(b"\0\0\0\1", b"\0\0\1")
    for nal in stream_bytes.split(b"\0\0\1")[1:]:
        packet = bytes([128, 225]) + bytes(10) + nal
        receiver.datagram_received(packet, ("other", 1))
        receiver.datagram_received(packet, ("base", 1))
    assert receiver.done.is_set()
    assert stream.decode_jpeg(receiver.nals).startswith(b"\xff\xd8")


async def test_entities(hass, fake_listener):
    entry = make_camera_entry(hass, **{
        CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23, CONF_WIRELESS_CAMERAS: "1, 2",
    })
    with patch.object(stream.MonitorService, "async_start", AsyncMock()), patch.object(
        stream.MonitorService, "async_snapshot", AsyncMock(return_value=b"jpeg")
    ) as snapshot:
        await setup(hass, entry)
        snapshot.assert_not_called()
        for number in (1, 2):
            entity = er.async_get(hass).async_get_entity_id(
                "camera", DOMAIN, f"{entry.entry_id}_wireless_camera_{number}"
            )
            await camera.async_get_image(hass, entity)
            snapshot.assert_awaited_with("wcam", number)
        await hass.config_entries.async_unload(entry.entry_id)


async def test_timeout_during_confirmation_stops():
    codes = []

    async def post(conn, identity, cgi, code, data):
        codes.append(code)
        if "confirm" in cgi:
            await asyncio.Event().wait()
        return {"result": 0}

    with patch.object(wcam, "post", post), pytest.raises(TimeoutError):
        await wcam.monitor_camera("base", "dummy", {}, Mock(),
                                  asyncio.get_running_loop().time() + 0.2,
                                  asyncio.Event(), asyncio.Event())
    assert codes == [1001, 347, 347, 303]
