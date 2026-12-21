from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_DEVICE_ID, CONF_HOST, CONF_VIANA_SIGNATURE, DATA_VIANA, DOMAIN

_REDACT = {CONF_DEVICE_ID, CONF_HOST, CONF_VIANA_SIGNATURE}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    manager = hass.data.get(DATA_VIANA, {}).get(entry.entry_id)
    return {
        "entry": async_redact_data(dict(entry.data), _REDACT),
        "data": coordinator.data,
        "doorbell": None if manager is None else {"connected": manager.connected, "ringing": manager.ringing},
    }
