from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .alarm_control_panel import device_info
from .const import DOMAIN
from .coordinator import DoorphoneCoordinator

_DESCRIPTIONS = (
    SensorEntityDescription(
        key="windowAlertTime",
        translation_key="last_sensor_alert",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="noLinkTime",
        translation_key="last_sensor_link_lost",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


def _parse_local_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    return parsed.replace(tzinfo=dt_util.get_default_time_zone())


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: DoorphoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(DoorphoneTimeSensor(coordinator, entry, d) for d in _DESCRIPTIONS)


class DoorphoneTimeSensor(CoordinatorEntity[DoorphoneCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: DoorphoneCoordinator, entry: ConfigEntry, description: SensorEntityDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> datetime | None:
        return _parse_local_time(self.coordinator.data["sensor_times"].get(self.entity_description.key))
