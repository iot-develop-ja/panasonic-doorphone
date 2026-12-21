from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEVICE_KIND_WINDOW_SENSOR, DOMAIN
from .coordinator import DoorphoneCoordinator


def _sensor_identifier(entry: ConfigEntry, device_no: int) -> tuple[str, str]:
    return (DOMAIN, f"{entry.entry_id}_sensor_{device_no}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: DoorphoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        DoorphoneOpeningSensor(coordinator, entry, device_no)
        for device_no, sensor in coordinator.data["sensors"].items()
        if sensor["deviceKind"] == DEVICE_KIND_WINDOW_SENSOR
    )

    @callback
    def _sync_device_names() -> None:
        registry = dr.async_get(hass)
        for device_no, sensor in coordinator.data["sensors"].items():
            device = registry.async_get_device(identifiers={_sensor_identifier(entry, device_no)})
            if device and not device.name_by_user and device.name != sensor["deviceName"]:
                registry.async_update_device(device.id, name=sensor["deviceName"])

    entry.async_on_unload(coordinator.async_add_listener(_sync_device_names))


class DoorphoneOpeningSensor(CoordinatorEntity[DoorphoneCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, coordinator: DoorphoneCoordinator, entry: ConfigEntry, device_no: int) -> None:
        super().__init__(coordinator)
        self._device_no = device_no
        self._attr_unique_id = f"{entry.entry_id}_sensor_{device_no}"
        self._attr_device_info = DeviceInfo(
            identifiers={_sensor_identifier(entry, device_no)},
            name=coordinator.data["sensors"][device_no]["deviceName"],
            manufacturer="Panasonic",
            via_device=(DOMAIN, entry.entry_id),
        )

    @property
    def available(self) -> bool:
        return super().available and self._device_no in self.coordinator.data["sensors"]

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        sensor = self.coordinator.data["sensors"].get(self._device_no)
        return {} if sensor is None else {"enable_status": sensor["EnableStatus"]}

    @property
    def is_on(self) -> bool | None:
        sensor = self.coordinator.data["sensors"].get(self._device_no)
        return None if sensor is None else sensor["deviceStatus"] == 1
