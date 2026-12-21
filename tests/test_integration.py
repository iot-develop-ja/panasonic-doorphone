from unittest.mock import patch

import pytest
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.panasonic_doorphone.api import DoorphoneConnectionError, DoorphoneError
from custom_components.panasonic_doorphone.const import CONF_DEVICE_ID, CONF_HOST, DOMAIN

API = "custom_components.panasonic_doorphone.api.DoorphoneApi"

HOME_INFO = {
    "data201": {
        "armMode": 0,
        "isRecording": False,
        "sdAlert": {"notEnough": False, "overWrite": True},
        "sensor": {"noLinkTime": "2025-04-10 10:38:00", "windowAlertTime": "2025-02-20 21:19:06"},
    }
}


def sensors(door_status=0):
    return [
        {"deviceNo": 1, "deviceKind": 2, "deviceName": "Camera 1", "deviceStatus": 0, "EnableStatus": 1},
        {"deviceNo": 74, "deviceKind": 4, "deviceName": "Window sensor 4", "deviceStatus": door_status, "EnableStatus": 1},
    ]


@pytest.fixture
def entry(hass: HomeAssistant):
    e = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1"}, unique_id="dev@1")
    e.add_to_hass(hass)
    return e


async def setup(hass, entry, arm_mode=0, door_status=0):
    info = {"data201": {**HOME_INFO["data201"], "armMode": arm_mode}}
    with patch(f"{API}.get_home_info", return_value=info), patch(f"{API}.get_sensors", return_value=sensors(door_status)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize(("mode", "state"), [(0, "disarmed"), (1, "armed_home"), (2, "armed_away")])
async def test_alarm_state_follows_base(hass, entry, mode, state):
    await setup(hass, entry, arm_mode=mode)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("alarm_control_panel.panasonic_doorphone").state == state


@pytest.mark.parametrize(
    ("service", "mode"),
    [("alarm_arm_home", 1), ("alarm_arm_away", 2), ("alarm_disarm", 0)],
)
async def test_alarm_services_set_mode(hass, entry, service, mode):
    await setup(hass, entry, arm_mode=2 if mode == 0 else 0)
    with patch(f"{API}.set_arm_mode") as set_mode, patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(
        f"{API}.get_sensors", return_value=sensors()
    ):
        await hass.services.async_call(
            ALARM_DOMAIN, service, {"entity_id": "alarm_control_panel.panasonic_doorphone"}, blocking=True
        )
    set_mode.assert_awaited_once_with(mode)


async def test_opening_sensor_only_for_window_sensors(hass, entry):
    await setup(hass, entry, door_status=1)
    assert hass.states.get("binary_sensor.window_sensor_4").state == STATE_ON
    assert hass.states.get("binary_sensor.camera_1") is None


async def test_opening_sensor_closed(hass, entry):
    await setup(hass, entry, door_status=0)
    assert hass.states.get("binary_sensor.window_sensor_4").state == STATE_OFF


async def test_last_alert_timestamp_sensor(hass, entry):
    await setup(hass, entry)
    from homeassistant.util import dt as dt_util

    state = hass.states.get("sensor.panasonic_doorphone_last_sensor_alert")
    local = dt_util.parse_datetime(state.state).astimezone(dt_util.get_default_time_zone())
    assert local.strftime("%Y-%m-%d %H:%M:%S") == "2025-02-20 21:19:06"


async def test_setup_retries_when_base_unreachable(hass, entry):
    with patch(f"{API}.get_home_info", side_effect=DoorphoneConnectionError("down")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_config_flow_creates_entry(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=sensors()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: " 192.0.2.1 ", CONF_DEVICE_ID: "dev@1"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1"}


@pytest.mark.parametrize(
    ("error", "key"),
    [(DoorphoneConnectionError("x"), "cannot_connect"), (DoorphoneError("x"), "invalid_auth"), (RuntimeError("x"), "unknown")],
)
async def test_config_flow_errors(hass, error, key):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    with patch(f"{API}.get_home_info", side_effect=error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}


async def test_config_flow_rejects_duplicate(hass, entry):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.9", CONF_DEVICE_ID: "dev@1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_diagnostics_redacts_identifiers(hass, entry):
    from custom_components.panasonic_doorphone.diagnostics import async_get_config_entry_diagnostics

    await setup(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"][CONF_DEVICE_ID] == "**REDACTED**"
    assert diag["entry"][CONF_HOST] == "**REDACTED**"


async def test_busy_base_keeps_previous_data(hass, entry):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from custom_components.panasonic_doorphone.api import DoorphoneBusyError

    await setup(hass, entry, arm_mode=2)
    with patch(f"{API}.get_home_info", side_effect=DoorphoneBusyError("busy")):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
        await hass.async_block_till_done()
    assert hass.states.get("alarm_control_panel.panasonic_doorphone").state == "armed_away"
    assert hass.states.get("binary_sensor.window_sensor_4").state == STATE_OFF


async def test_other_errors_make_entities_unavailable(hass, entry):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await setup(hass, entry, arm_mode=2)
    with patch(f"{API}.get_home_info", side_effect=DoorphoneError("boom")):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
        await hass.async_block_till_done()
    assert hass.states.get("alarm_control_panel.panasonic_doorphone").state == "unavailable"


async def test_sensor_name_follows_base_unit(hass, entry):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await setup(hass, entry)
    renamed = sensors()
    renamed[1]["deviceName"] = "Back door"
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=renamed):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
        await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.window_sensor_4")
    assert state.attributes["friendly_name"] == "Back door"


async def test_sensor_stays_available_when_base_reports_disabled(hass, entry):
    disabled = sensors(door_status=1)
    for sensor in disabled:
        sensor["EnableStatus"] = 0
    info = {"data201": {**HOME_INFO["data201"], "armMode": 2}}
    with patch(f"{API}.get_home_info", return_value=info), patch(f"{API}.get_sensors", return_value=disabled):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.window_sensor_4")
    assert state.state == STATE_ON
    assert state.attributes["enable_status"] == 0
