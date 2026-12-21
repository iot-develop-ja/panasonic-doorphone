from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ARM_MODE_AWAY, ARM_MODE_DISARMED, ARM_MODE_HOME, CONF_HOST, DOMAIN
from .coordinator import DoorphoneCoordinator

_STATES = {
    ARM_MODE_DISARMED: AlarmControlPanelState.DISARMED,
    ARM_MODE_HOME: AlarmControlPanelState.ARMED_HOME,
    ARM_MODE_AWAY: AlarmControlPanelState.ARMED_AWAY,
}


def device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="Panasonic Doorphone",
        manufacturer="Panasonic",
        configuration_url=f"https://{entry.data[CONF_HOST]}",
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: DoorphoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([DoorphoneAlarmPanel(coordinator, entry)])


class DoorphoneAlarmPanel(CoordinatorEntity[DoorphoneCoordinator], AlarmControlPanelEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_code_format = None
    _attr_code_arm_required = False
    _attr_supported_features = AlarmControlPanelEntityFeature.ARM_HOME | AlarmControlPanelEntityFeature.ARM_AWAY

    def __init__(self, coordinator: DoorphoneCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_alarm"
        self._attr_device_info = device_info(entry)

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        return _STATES.get(self.coordinator.data["arm_mode"])

    async def _set_mode(self, mode: int) -> None:
        await self.coordinator.api.set_arm_mode(mode)
        self.coordinator.data["arm_mode"] = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._set_mode(ARM_MODE_DISARMED)

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._set_mode(ARM_MODE_HOME)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._set_mode(ARM_MODE_AWAY)
