from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import DoorphoneApi, DoorphoneError
from .const import DOMAIN, UPDATE_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class DoorphoneCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry, api: DoorphoneApi) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.api = api

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            info = await self.api.get_home_info()
            sensors = await self.api.get_sensors()
        except DoorphoneError as err:
            raise UpdateFailed(str(err)) from err
        return {
            "arm_mode": info["data201"]["armMode"],
            "sensors": {s["deviceNo"]: s for s in sensors},
        }
