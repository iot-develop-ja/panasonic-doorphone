from __future__ import annotations

from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DoorphoneApi
from .const import (
    CONF_BASE_VIANA_ID,
    CONF_CLIP_DIR,
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_SIP_TERMINAL,
    CONF_VIANA_SIGNATURE,
    DATA_MONITOR,
    DATA_VIANA,
    DOMAIN,
)
from .coordinator import DoorphoneCoordinator
from .manager import VianaManager
from .stream import MonitorService

def default_clip_dir(hass: HomeAssistant, configured: str | None) -> Path:
    if configured:
        return Path(configured)
    media = hass.config.media_dirs.get("local") or hass.config.path("media")
    return Path(media) / "doorphone"


PLATFORMS = ["alarm_control_panel", "binary_sensor", "camera", "event", "sensor"]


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
    service = None
    if manager is not None and entry.data.get(CONF_BASE_VIANA_ID) and entry.data.get(CONF_SIP_TERMINAL):
        service = MonitorService(
            hass,
            manager,
            entry.data[CONF_HOST],
            entry.data[CONF_BASE_VIANA_ID],
            str(entry.data[CONF_SIP_TERMINAL]),
            entry.data[CONF_DEVICE_ID].split("@", 1)[0],
            device_id=entry.data[CONF_DEVICE_ID],
            clip_dir=default_clip_dir(hass, entry.data.get(CONF_CLIP_DIR)),
        )
        hass.data.setdefault(DATA_MONITOR, {})[entry.entry_id] = service
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if manager is not None:
        manager.async_start()
    if service is not None:
        await service.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    service = hass.data.get(DATA_MONITOR, {}).pop(entry.entry_id, None)
    if service is not None:
        await service.async_stop()
    manager = hass.data.get(DATA_VIANA, {}).pop(entry.entry_id, None)
    if manager is not None:
        await manager.async_stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok
