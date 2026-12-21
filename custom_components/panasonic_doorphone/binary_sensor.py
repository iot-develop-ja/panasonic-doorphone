from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alarm_control_panel import device_info
from .const import DEVICE_KIND_WINDOW_SENSOR, DOMAIN
from .coordinator import DoorphoneCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: DoorphoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        DoorphoneOpeningSensor(coordinator, entry, device_no)
        for device_no, sensor in coordinator.data["sensors"].items()
        if sensor["deviceKind"] == DEVICE_KIND_WINDOW_SENSOR
    )


class DoorphoneOpeningSensor(CoordinatorEntity[DoorphoneCoordinator], BinarySensorEntity):
    _attr_has_entity_name = False
    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, coordinator: DoorphoneCoordinator, entry: ConfigEntry, device_no: int) -> None:
        super().__init__(coordinator)
        self._device_no = device_no
        self._attr_unique_id = f"{entry.entry_id}_sensor_{device_no}"
        self._attr_device_info = device_info(entry)

    @property
    def name(self) -> str | None:
        sensor = self.coordinator.data["sensors"].get(self._device_no)
        return sensor["deviceName"] if sensor else f"Sensor {self._device_no}"

    @property
    def available(self) -> bool:
        sensor = self.coordinator.data["sensors"].get(self._device_no)
        return super().available and sensor is not None and sensor["EnableStatus"] == 1

    @property
    def is_on(self) -> bool | None:
        sensor = self.coordinator.data["sensors"].get(self._device_no)
        return None if sensor is None else sensor["deviceStatus"] == 1
