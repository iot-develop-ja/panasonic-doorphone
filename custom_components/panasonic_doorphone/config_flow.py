from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import DoorphoneApi, DoorphoneConnectionError, DoorphoneError
from .const import CONF_DEVICE_ID, CONF_HOST, CONF_REMOVE_VIANA_SIGNATURE, CONF_VIANA_SIGNATURE, DOMAIN
from .viana import is_valid_signature

_LOGGER = logging.getLogger(__name__)

_SIGNATURE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _check_base_unit(hass, host: str, device_id: str) -> str | None:
    session = async_create_clientsession(hass, verify_ssl=False)
    try:
        await DoorphoneApi(session, host, device_id).get_home_info()
    except DoorphoneConnectionError:
        return "cannot_connect"
    except DoorphoneError:
        return "invalid_auth"
    except Exception:
        _LOGGER.exception("Unexpected error")
        return "unknown"
    return None


class DoorphoneConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            device_id = user_input[CONF_DEVICE_ID].strip()
            signature = (user_input.get(CONF_VIANA_SIGNATURE) or "").strip()
            await self.async_set_unique_id(device_id)
            self._abort_if_unique_id_configured()
            if signature and not is_valid_signature(signature):
                errors[CONF_VIANA_SIGNATURE] = "invalid_viana_signature"
            elif error := await _check_base_unit(self.hass, host, device_id):
                errors["base"] = error
            else:
                data = {CONF_HOST: host, CONF_DEVICE_ID: device_id}
                if signature:
                    data[CONF_VIANA_SIGNATURE] = signature
                return self.async_create_entry(title=f"Panasonic Doorphone ({host})", data=data)

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=(user_input or {}).get(CONF_HOST, "")): str,
                vol.Required(CONF_DEVICE_ID, default=(user_input or {}).get(CONF_DEVICE_ID, "")): str,
                vol.Optional(CONF_VIANA_SIGNATURE): _SIGNATURE_SELECTOR,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            signature = (user_input.get(CONF_VIANA_SIGNATURE) or "").strip()
            if signature and not is_valid_signature(signature):
                errors[CONF_VIANA_SIGNATURE] = "invalid_viana_signature"
            elif error := await _check_base_unit(self.hass, host, entry.data[CONF_DEVICE_ID]):
                errors["base"] = error
            else:
                data = {**entry.data, CONF_HOST: host}
                if signature:
                    data[CONF_VIANA_SIGNATURE] = signature
                elif user_input.get(CONF_REMOVE_VIANA_SIGNATURE):
                    data.pop(CONF_VIANA_SIGNATURE, None)
                return self.async_update_reload_and_abort(entry, data=data)

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): str,
                vol.Optional(CONF_VIANA_SIGNATURE): _SIGNATURE_SELECTOR,
                vol.Optional(CONF_REMOVE_VIANA_SIGNATURE, default=False): bool,
            }
        )
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)
