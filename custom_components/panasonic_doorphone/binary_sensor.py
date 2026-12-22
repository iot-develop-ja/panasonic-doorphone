from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alarm_control_panel import device_info
from .const import CONF_SENSOR_CAMERA, CONF_WIRELESS_CAMERAS, DATA_VIANA, DEVICE_KIND_WINDOW_SENSOR, DOMAIN
from .coordinator import DoorphoneCoordinator
from .manager import VianaManager


def _sensor_identifier(entry: ConfigEntry, device_no: int) -> tuple[str, str]:
    return (DOMAIN, f"{entry.entry_id}_sensor_{device_no}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: DoorphoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        DoorphoneOpeningSensor(coordinator, entry, device_no)
        for device_no, sensor in coordinator.data["sensors"].items()
        if sensor["deviceKind"] == DEVICE_KIND_WINDOW_SENSOR
    )

    manager: VianaManager | None = hass.data.get(DATA_VIANA, {}).get(entry.entry_id)
    if manager is not None:
        sensors = [
            DoorphoneRingingSensor(manager, entry),
            DoorphoneCloudSensor(manager, entry),
            DoorphoneMotionSensor(manager, entry, "door", 1, "door_motion"),
        ]
        if entry.data.get(CONF_SENSOR_CAMERA):
            sensors.append(DoorphoneMotionSensor(manager, entry, "nwcam", 1, "sensor_camera_motion"))
        numbers = entry.data.get(CONF_WIRELESS_CAMERAS, "")
        for number in dict.fromkeys(int(n) for n in numbers.split(",") if n):
            sensors.append(DoorphoneMotionSensor(manager, entry, "wcam", number, "wireless_camera_motion"))
        async_add_entities(sensors)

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


class _ManagerSensor(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: VianaManager, entry: ConfigEntry, key: str) -> None:
        self._manager = manager
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._manager.async_subscribe(self._handle))

    @callback
    def _handle(self, kind: str) -> None:
        self.async_write_ha_state()


class DoorphoneRingingSensor(_ManagerSensor):
    _attr_translation_key = "ringing"

    def __init__(self, manager: VianaManager, entry: ConfigEntry) -> None:
        super().__init__(manager, entry, "ringing")

    @property
    def is_on(self) -> bool:
        return self._manager.ringing


class DoorphoneCloudSensor(_ManagerSensor):
    _attr_translation_key = "cloud_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, manager: VianaManager, entry: ConfigEntry) -> None:
        super().__init__(manager, entry, "cloud_connected")

    @property
    def is_on(self) -> bool:
        return self._manager.connected


class DoorphoneMotionSensor(_ManagerSensor):
    """On while the base reports a motion event for one camera (a call in progress that is not ringing)."""

    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, manager: VianaManager, entry: ConfigEntry, device_name: str, device_no: int, key: str) -> None:
        super().__init__(manager, entry, key if device_name != "wcam" else f"{key}_{device_no}")
        self._attr_translation_key = key
        if device_name == "wcam":
            self._attr_translation_placeholders = {"number": str(device_no)}
        self._device = (device_name, device_no)

    @property
    def is_on(self) -> bool:
        return self._device in self._manager.motion
