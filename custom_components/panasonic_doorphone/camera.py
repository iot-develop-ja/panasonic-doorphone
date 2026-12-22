from __future__ import annotations

import time

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alarm_control_panel import device_info
from .const import CONF_SENSOR_CAMERA, CONF_WIRELESS_CAMERAS, DATA_MONITOR, DATA_VIANA
from .manager import VianaManager
from .stream import MonitorService

MIN_INTERVAL = 10.0


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    service: MonitorService | None = hass.data.get(DATA_MONITOR, {}).get(entry.entry_id)
    manager: VianaManager | None = hass.data.get(DATA_VIANA, {}).get(entry.entry_id)
    if service is not None and manager is not None:
        cameras = [DoorphoneCamera(service, manager, entry, "door", 1, "door_camera")]
        if entry.data.get(CONF_SENSOR_CAMERA):
            cameras.append(DoorphoneCamera(service, manager, entry, "nwcam", 1, "sensor_camera"))
        numbers = entry.data.get(CONF_WIRELESS_CAMERAS, "")
        for number in dict.fromkeys(int(n) for n in numbers.split(",") if n):
            cameras.append(DoorphoneCamera(service, manager, entry, "wcam", number, "wireless_camera"))
        async_add_entities(cameras)


class DoorphoneCamera(Camera):
    """Still image from the door camera. The camera is only used while an image is fetched."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, service: MonitorService, manager: VianaManager, entry: ConfigEntry, device_name: str, device_no: int, key: str
    ) -> None:
        super().__init__()
        self._service = service
        self._manager = manager
        self._device_name = device_name
        self._device_no = device_no
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        if device_name == "wcam":
            self._attr_unique_id += f"_{device_no}"
            self._attr_translation_placeholders = {"number": str(device_no)}
        self._attr_device_info = device_info(entry)
        self._image: bytes | None = None
        self._taken = 0.0

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._manager.async_subscribe(self._handle))

    @callback
    def _handle(self, kind: str) -> None:
        if kind == "clip" and self._device_name == "door" and self._service.last_image is not None:
            self._image = self._service.last_image
            self._taken = time.monotonic()
            self.async_write_ha_state()
        elif kind == "connection":
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._manager.connected

    async def _refresh(self) -> None:
        image = await self._service.async_snapshot(self._device_name, self._device_no)
        if image is not None:
            self._image = image
            self._taken = time.monotonic()
            self.async_write_ha_state()

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        if self._image is None or time.monotonic() - self._taken >= MIN_INTERVAL:
            await self._refresh()
        return self._image
