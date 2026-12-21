from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DoorphoneApi, DoorphoneConnectionError, DoorphoneError
from .const import CONF_DEVICE_ID, CONF_HOST, DOMAIN

_LOGGER = logging.getLogger(__name__)


class DoorphoneConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            device_id = user_input[CONF_DEVICE_ID].strip()
            await self.async_set_unique_id(device_id)
            self._abort_if_unique_id_configured()
            session = async_create_clientsession(self.hass, verify_ssl=False)
            try:
                await DoorphoneApi(session, host, device_id).get_home_info()
            except DoorphoneConnectionError:
                errors["base"] = "cannot_connect"
            except DoorphoneError:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected error")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=f"Panasonic Doorphone ({host})",
                    data={CONF_HOST: host, CONF_DEVICE_ID: device_id},
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=(user_input or {}).get(CONF_HOST, "")): str,
                vol.Required(CONF_DEVICE_ID, default=(user_input or {}).get(CONF_DEVICE_ID, "")): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)
