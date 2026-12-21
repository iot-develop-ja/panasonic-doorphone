import asyncio
import base64
from unittest.mock import patch

import pytest
from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.panasonic_doorphone import manager as manager_module
from custom_components.panasonic_doorphone.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_REMOVE_VIANA_SIGNATURE,
    CONF_VIANA_SIGNATURE,
    DATA_VIANA,
    DOMAIN,
)
from custom_components.panasonic_doorphone.diagnostics import async_get_config_entry_diagnostics
from custom_components.panasonic_doorphone.viana import RingEvent, VianaError, is_valid_signature

from .test_integration import API, HOME_INFO, sensors

SIGNATURE = base64.b64encode(("a" * 24 + ":" + "b" * 256).encode()).decode()
OTHER_SIGNATURE = base64.b64encode(("c" * 24 + ":" + "d" * 256).encode()).decode()


class FakeListener:
    instances: list = []
    current = None
    fail_next = 0
    drop = False
    hold: asyncio.Event

    def __init__(self, session, signature, *, ssl_context=None, on_ring=None, on_connection=None, **_):
        self.signature = signature
        self._on_ring = on_ring
        self._on_connection = on_connection
        FakeListener.instances.append(self)

    async def connect_once(self, *args, **kwargs):
        if FakeListener.fail_next > 0:
            FakeListener.fail_next -= 1
            raise VianaError("down")
        FakeListener.current = self
        self._on_connection(True)
        try:
            await FakeListener.hold.wait()
        finally:
            self._on_connection(False)
        if FakeListener.drop:
            FakeListener.drop = False
            FakeListener.hold.clear()
            raise VianaError("closed")


@pytest.fixture
def fake_listener():
    FakeListener.instances = []
    FakeListener.current = None
    FakeListener.fail_next = 0
    FakeListener.drop = False
    FakeListener.hold = asyncio.Event()
    delays: list[float] = []

    async def _sleep(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    with patch.object(manager_module, "VianaListener", FakeListener), patch.object(
        manager_module, "build_ssl_context", return_value=None
    ), patch.object(manager_module, "_sleep", _sleep):
        yield delays


def make_entry(hass, signature=SIGNATURE):
    data = {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1"}
    if signature:
        data[CONF_VIANA_SIGNATURE] = signature
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="dev@1")
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry):
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=sensors()):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def wait_for(predicate, tries=200):
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was not reached")


def entity_id(hass, domain, entry, key):
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{key}")


async def test_no_signature_means_no_doorbell(hass, fake_listener):
    entry = make_entry(hass, signature=None)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert FakeListener.instances == []
    assert entity_id(hass, "event", entry, "doorbell") is None
    assert entity_id(hass, "binary_sensor", entry, "ringing") is None
    assert DATA_VIANA not in hass.data or entry.entry_id not in hass.data[DATA_VIANA]


async def test_ring_updates_entities(hass, fake_listener):
    entry = make_entry(hass)
    await setup(hass, entry)
    manager = hass.data[DATA_VIANA][entry.entry_id]
    await wait_for(lambda: manager.connected)
    assert FakeListener.instances[0].signature == SIGNATURE

    bell = entity_id(hass, "event", entry, "doorbell")
    ringing = entity_id(hass, "binary_sensor", entry, "ringing")
    cloud = entity_id(hass, "binary_sensor", entry, "cloud_connected")
    assert hass.states.get(cloud).state == STATE_ON
    assert hass.states.get(ringing).state == STATE_OFF
    assert hass.states.get(bell).attributes["device_class"] == "doorbell"

    FakeListener.current._on_ring(RingEvent(True))
    await hass.async_block_till_done()
    assert hass.states.get(ringing).state == STATE_ON
    assert hass.states.get(bell).attributes["event_type"] == "ring"
    first_change = hass.states.get(bell).state

    FakeListener.current._on_ring(RingEvent(False))
    await hass.async_block_till_done()
    assert hass.states.get(ringing).state == STATE_OFF
    assert hass.states.get(bell).state == first_change

    await hass.config_entries.async_unload(entry.entry_id)


async def test_reconnects_with_backoff(hass, fake_listener):
    FakeListener.fail_next = 3
    entry = make_entry(hass)
    await setup(hass, entry)
    manager = hass.data[DATA_VIANA][entry.entry_id]
    await wait_for(lambda: manager.connected)
    assert fake_listener[:3] == [2.0, 4.0, 8.0]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_connection_loss_clears_state_and_reconnects(hass, fake_listener):
    entry = make_entry(hass)
    await setup(hass, entry)
    manager = hass.data[DATA_VIANA][entry.entry_id]
    await wait_for(lambda: manager.connected)
    FakeListener.current._on_ring(RingEvent(True))
    assert manager.ringing

    FakeListener.drop = True
    FakeListener.hold.set()
    await wait_for(lambda: not manager.connected)
    assert not manager.ringing
    await wait_for(lambda: manager.connected)
    assert fake_listener[-1] == 2.0
    await hass.config_entries.async_unload(entry.entry_id)


async def test_unload_stops_the_channel(hass, fake_listener):
    entry = make_entry(hass)
    await setup(hass, entry)
    manager = hass.data[DATA_VIANA][entry.entry_id]
    await wait_for(lambda: manager.connected)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id not in hass.data[DATA_VIANA]
    assert not manager.connected
    assert manager._task is None


async def test_diagnostics_redact_signature(hass, fake_listener):
    entry = make_entry(hass)
    await setup(hass, entry)
    await wait_for(lambda: hass.data[DATA_VIANA][entry.entry_id].connected)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"][CONF_VIANA_SIGNATURE] == REDACTED
    assert SIGNATURE not in str(diag)
    assert diag["doorbell"] == {"connected": True, "ringing": False}
    await hass.config_entries.async_unload(entry.entry_id)


def test_signature_validation():
    assert is_valid_signature(SIGNATURE)
    assert not is_valid_signature("")
    assert not is_valid_signature("not base64!")
    assert not is_valid_signature(base64.b64encode(b"short").decode())
    assert not is_valid_signature(base64.b64encode(("x" * 24 + ":" + "y" * 256).encode()).decode())


async def test_user_flow_with_optional_signature(hass, fake_listener):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=sensors()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1", CONF_VIANA_SIGNATURE: f" {SIGNATURE} "},
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_VIANA_SIGNATURE] == SIGNATURE
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_user_flow_rejects_bad_signature(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1", CONF_VIANA_SIGNATURE: "oops"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_VIANA_SIGNATURE: "invalid_viana_signature"}


async def test_user_flow_without_signature(hass, fake_listener):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=sensors()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1", CONF_DEVICE_ID: "dev@1"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_VIANA_SIGNATURE not in result["data"]


async def reconfigure(hass, entry, user_input):
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch(f"{API}.get_home_info", return_value=HOME_INFO), patch(f"{API}.get_sensors", return_value=sensors()):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
        await hass.async_block_till_done()
    return result


async def test_reconfigure_adds_changes_and_removes_signature(hass, fake_listener):
    entry = make_entry(hass, signature=None)
    await setup(hass, entry)
    assert DATA_VIANA not in hass.data or entry.entry_id not in hass.data[DATA_VIANA]

    result = await reconfigure(hass, entry, {CONF_HOST: "192.0.2.5", CONF_VIANA_SIGNATURE: SIGNATURE})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.0.2.5"
    assert entry.data[CONF_VIANA_SIGNATURE] == SIGNATURE
    await wait_for(lambda: hass.data[DATA_VIANA][entry.entry_id].connected)
    assert entity_id(hass, "event", entry, "doorbell") is not None

    await reconfigure(hass, entry, {CONF_HOST: "192.0.2.5"})
    assert entry.data[CONF_VIANA_SIGNATURE] == SIGNATURE

    await reconfigure(hass, entry, {CONF_HOST: "192.0.2.5", CONF_VIANA_SIGNATURE: OTHER_SIGNATURE})
    assert entry.data[CONF_VIANA_SIGNATURE] == OTHER_SIGNATURE

    await reconfigure(hass, entry, {CONF_HOST: "192.0.2.5", CONF_REMOVE_VIANA_SIGNATURE: True})
    assert CONF_VIANA_SIGNATURE not in entry.data
    assert entry.entry_id not in hass.data.get(DATA_VIANA, {})
    await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_rejects_bad_signature(hass, fake_listener):
    entry = make_entry(hass, signature=None)
    await setup(hass, entry)
    result = await reconfigure(hass, entry, {CONF_HOST: "192.0.2.1", CONF_VIANA_SIGNATURE: "oops"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_VIANA_SIGNATURE: "invalid_viana_signature"}
    await hass.config_entries.async_unload(entry.entry_id)


def test_bundled_ca_files_load():
    import ssl

    from custom_components.panasonic_doorphone.viana import build_ssl_context
    from custom_components.panasonic_doorphone.viana.tls import CA_DIR

    files = sorted(CA_DIR.glob("*.pem"))
    assert len(files) >= 3
    assert all("PRIVATE KEY" not in path.read_text() for path in files)
    ctx = build_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert not ctx.verify_flags & ssl.VERIFY_X509_STRICT
