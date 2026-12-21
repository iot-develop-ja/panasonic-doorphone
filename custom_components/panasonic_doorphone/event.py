from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alarm_control_panel import device_info
from .const import DATA_VIANA
from .manager import VianaManager


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    manager: VianaManager | None = hass.data.get(DATA_VIANA, {}).get(entry.entry_id)
    if manager is not None:
        async_add_entities([DoorphoneDoorbell(manager, entry)])


class DoorphoneDoorbell(EventEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "doorbell"
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ["ring"]
    _attr_should_poll = False

    def __init__(self, manager: VianaManager, entry: ConfigEntry) -> None:
        self._manager = manager
        self._attr_unique_id = f"{entry.entry_id}_doorbell"
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._manager.async_subscribe(self._handle))

    @callback
    def _handle(self, kind: str) -> None:
        if kind == "ring":
            self._trigger_event("ring")
            self.async_write_ha_state()
