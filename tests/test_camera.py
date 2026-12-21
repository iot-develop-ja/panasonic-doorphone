from fractions import Fraction
from unittest.mock import AsyncMock, patch

import av
import numpy as np
from homeassistant.components import camera
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.panasonic_doorphone import camera as camera_module
from custom_components.panasonic_doorphone import stream
from custom_components.panasonic_doorphone.const import (
    CONF_BASE_VIANA_ID,
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_SIP_TERMINAL,
    CONF_VIANA_SIGNATURE,
    DATA_MONITOR,
    DOMAIN,
)

from .test_doorbell import SIGNATURE, fake_listener, setup, wait_for  # noqa: F401
from .test_doorbell import FakeListener


def h264_nals() -> list[bytes]:
    codec = av.CodecContext.create("libx264", "w")
    codec.width, codec.height, codec.pix_fmt = 64, 48, "yuv420p"
    codec.time_base = Fraction(1, 25)
    codec.options = {"preset": "ultrafast", "tune": "zerolatency", "bf": "0"}
    frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), 128, dtype=np.uint8), format="rgb24")
    packets = codec.encode(frame) + codec.encode(None)
    data = b"".join(bytes(p) for p in packets)
    parts = data.split(b"\x00\x00\x00\x01")[1:]
    return [b"\x00\x00\x00\x01" + part for part in parts]


def test_decode_jpeg_from_an_idr_frame():
    jpeg = stream.decode_jpeg(h264_nals())
    assert jpeg is not None and jpeg[:2] == b"\xff\xd8"


def test_decode_jpeg_without_a_frame():
    assert stream.decode_jpeg([b"\x00\x00\x00\x01\x09\x10"]) is None


def make_camera_entry(hass, **extra):
    data = {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "aabbccddeeff@1234567890123456", CONF_VIANA_SIGNATURE: SIGNATURE, **extra}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=data[CONF_DEVICE_ID])
    entry.add_to_hass(hass)
    return entry


async def test_no_camera_without_base_id_and_terminal(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass)
    await setup(hass, entry)
    assert DOMAIN not in hass.data or entry.entry_id not in hass.data.get(DATA_MONITOR, {})
    assert er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_door_camera") is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_camera_serves_a_snapshot_and_caches_it(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass, **{CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23})
    with patch.object(stream.MonitorService, "async_start", AsyncMock()), patch.object(
        stream.MonitorService, "async_snapshot", AsyncMock(return_value=b"\xff\xd8jpeg")
    ) as snapshot:
        await setup(hass, entry)
        entity = er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_door_camera")
        assert entity is not None
        image = await camera.async_get_image(hass, entity)
        assert image.content == b"\xff\xd8jpeg"
        await camera.async_get_image(hass, entity)
        assert snapshot.await_count == 1
        await hass.config_entries.async_unload(entry.entry_id)


async def test_camera_is_busy_returns_the_last_image(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass, **{CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23})
    with patch.object(stream.MonitorService, "async_start", AsyncMock()), patch.object(
        stream.MonitorService, "async_snapshot", AsyncMock(side_effect=[b"\xff\xd8one", None])
    ):
        await setup(hass, entry)
        entity = er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_door_camera")
        first = await camera.async_get_image(hass, entity)
        with patch.object(camera_module, "MIN_INTERVAL", 0.0):
            second = await camera.async_get_image(hass, entity)
        assert first.content == second.content == b"\xff\xd8one"
        await hass.config_entries.async_unload(entry.entry_id)
