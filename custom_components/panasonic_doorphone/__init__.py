from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DoorphoneApi
from .const import CONF_DEVICE_ID, CONF_HOST, CONF_VIANA_SIGNATURE, DATA_VIANA, DOMAIN
from .coordinator import DoorphoneCoordinator
from .manager import VianaManager

PLATFORMS = ["alarm_control_panel", "binary_sensor", "event", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_create_clientsession(hass, verify_ssl=False)
    api = DoorphoneApi(session, entry.data[CONF_HOST], entry.data[CONF_DEVICE_ID])
    coordinator = DoorphoneCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Panasonic Doorphone",
        manufacturer="Panasonic",
        configuration_url=f"https://{entry.data[CONF_HOST]}",
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    manager = None
    if signature := entry.data.get(CONF_VIANA_SIGNATURE):
        manager = VianaManager(hass, entry, signature)
        hass.data.setdefault(DATA_VIANA, {})[entry.entry_id] = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if manager is not None:
        manager.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = hass.data.get(DATA_VIANA, {}).pop(entry.entry_id, None)
    if manager is not None:
        await manager.async_stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok
