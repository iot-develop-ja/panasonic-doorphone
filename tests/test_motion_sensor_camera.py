import json
from unittest.mock import AsyncMock, patch

from homeassistant.components import camera
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.helpers import entity_registry as er

from custom_components.panasonic_doorphone import stream
from custom_components.panasonic_doorphone.const import (
    CONF_BASE_VIANA_ID,
    CONF_SENSOR_CAMERA,
    CONF_SIP_TERMINAL,
    DATA_VIANA,
    DOMAIN,
)
from custom_components.panasonic_doorphone.viana import active_calls
from custom_components.panasonic_doorphone.viana.kick import KickEnvelope

from .test_camera import make_camera_entry
from .test_doorbell import fake_listener, setup, wait_for  # noqa: F401


def notice(*calls):
    payload = {"request": "notifyState", "attr": {"callStateArray": [{"mainCall": c} if c else None for c in calls]}}
    return KickEnvelope(root="notice", command="kick", params={"JSON": json.dumps(payload)})


def test_active_calls_lists_motion_events_only():
    assert active_calls(notice({"deviceName": "nwcam", "deviceNo": 1, "isRingSetting": False})) == {("nwcam", 1)}
    assert active_calls(notice({"deviceName": "door", "deviceNo": 1, "isRingSetting": True})) == set()
    assert active_calls(notice(None, None)) == set()


def test_wireless_camera_motion_is_reported_with_ring_setting_true():
    assert active_calls(notice({"deviceName": "wcam", "deviceNo": 1, "isRingSetting": True})) == {("wcam", 1)}


def test_wireless_camera_motion_is_not_a_doorbell():
    from custom_components.panasonic_doorphone.viana import detect_ring

    assert detect_ring(notice({"deviceName": "wcam", "deviceNo": 1, "isRingSetting": True})) is False
    assert active_calls(KickEnvelope(root="notice", command="kick", params={})) is None


async def test_motion_sensors_follow_the_call_state(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass, **{CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23, CONF_SENSOR_CAMERA: True})
    with patch.object(stream.MonitorService, "async_start", AsyncMock()):
        await setup(hass, entry)
        manager = hass.data[DATA_VIANA][entry.entry_id]
        await wait_for(lambda: manager.connected)
        registry = er.async_get(hass)
        door = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_door_motion")
        sensor = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_sensor_camera_motion")
        assert hass.states.get(door).state == STATE_OFF and hass.states.get(sensor).state == STATE_OFF
        assert hass.states.get(sensor).attributes["device_class"] == "motion"

        manager._on_notice(notice({"deviceName": "nwcam", "deviceNo": 1, "isRingSetting": False}))
        await hass.async_block_till_done()
        assert hass.states.get(sensor).state == STATE_ON and hass.states.get(door).state == STATE_OFF

        manager._on_notice(notice(None, None, None))
        await hass.async_block_till_done()
        assert hass.states.get(sensor).state == STATE_OFF
        await hass.config_entries.async_unload(entry.entry_id)


async def test_sensor_camera_entity_takes_its_own_snapshot(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass, **{CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23, CONF_SENSOR_CAMERA: True})
    with patch.object(stream.MonitorService, "async_start", AsyncMock()), patch.object(
        stream.MonitorService, "async_snapshot", AsyncMock(return_value=b"\xff\xd8s")
    ) as snapshot:
        await setup(hass, entry)
        entity = er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_sensor_camera")
        assert entity is not None
        image = await camera.async_get_image(hass, entity)
        assert image.content == b"\xff\xd8s"
        snapshot.assert_awaited_once_with("nwcam", 1)
        await hass.config_entries.async_unload(entry.entry_id)


async def test_no_sensor_camera_entities_by_default(hass, fake_listener):  # noqa: F811
    entry = make_camera_entry(hass, **{CONF_BASE_VIANA_ID: "1" * 16, CONF_SIP_TERMINAL: 23})
    with patch.object(stream.MonitorService, "async_start", AsyncMock()):
        await setup(hass, entry)
        registry = er.async_get(hass)
        assert registry.async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_sensor_camera") is None
        assert registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_sensor_camera_motion") is None
        assert registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_door_motion") is not None
        await hass.config_entries.async_unload(entry.entry_id)
