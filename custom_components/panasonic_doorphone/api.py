from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

import aiohttp

from .const import (
    ARM_MODE_AWAY,
    ARM_MODE_DISARMED,
    ARM_MODE_HOME,
    DATA_INTERFACE_VER,
    REQUEST_HOME_INFO,
    REQUEST_SENSOR_LIST,
    REQUEST_SET_ARM_MODE,
    REQUEST_SETUP_END,
    REQUEST_SETUP_START,
    SET_ARM_RETRIES,
)

_LOGGER = logging.getLogger(__name__)

_POLL_INTERVAL = 0.3
_POLL_ATTEMPTS = 30
_TIMEOUT = aiohttp.ClientTimeout(total=10)
_RESULT_PENDING = 1
_RESULT_BUSY = 100


class DoorphoneError(Exception):
    pass


class DoorphoneConnectionError(DoorphoneError):
    pass


class DoorphoneBusyError(DoorphoneError):
    pass


class DoorphoneApi:
    def __init__(self, session: aiohttp.ClientSession, host: str, device_id: str) -> None:
        self._session = session
        self._host = host
        self._device_id = device_id
        self._lock = asyncio.Lock()

    async def _post(self, cgi: str, code: int, data: dict[str, Any] | None) -> dict[str, Any]:
        body: dict[str, Any] = {"request": code, "inHouse": True}
        if data is not None:
            body["data"] = data
        payload = f"sipnum={self._device_id}&request={json.dumps(body, indent=4)}"
        url = f"https://{self._host}:443/cgi-bin/{cgi}"
        headers = {"Content-type": "application/json", "Accept": "application/json"}
        try:
            async with self._session.post(url, data=payload.encode(), headers=headers, timeout=_TIMEOUT) as resp:
                if resp.status != 200:
                    raise DoorphoneError(f"HTTP {resp.status} from {cgi}")
                return json.loads(await resp.text())
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise DoorphoneConnectionError(str(err)) from err
        except ValueError as err:
            raise DoorphoneError(f"Invalid response from {cgi}") from err

    async def _request_locked(self, code: int, data: dict[str, Any] | None = None) -> dict[str, Any]:
        first = await self._post("devm_request.cgi", code, data)
        if first.get("result") == _RESULT_BUSY:
            raise DoorphoneBusyError(f"Request {code}: base unit is busy")
        if first.get("result") != 0:
            raise DoorphoneError(f"Request {code} rejected: {first.get('result')}")
        for _ in range(_POLL_ATTEMPTS):
            result = await self._post("devm_confirm_result.cgi", code, None)
            if result.get("result") != _RESULT_PENDING:
                if result.get("result") == _RESULT_BUSY:
                    raise DoorphoneBusyError(f"Request {code}: base unit is busy")
                if result.get("result") != 0:
                    raise DoorphoneError(f"Request {code} failed: {result.get('result')}")
                return result
            await asyncio.sleep(_POLL_INTERVAL)
        raise DoorphoneError(f"Request {code} timed out")

    async def _request(self, code: int, data: dict[str, Any] | None = None) -> dict[str, Any]:
        async with self._lock:
            return await self._request_locked(code, data)

    async def get_home_info(self) -> dict[str, Any]:
        now = datetime.now().astimezone()
        result = await self._request(
            REQUEST_HOME_INFO,
            {
                "dataInterfaceVer": DATA_INTERFACE_VER,
                "offsetUTC": int(now.utcoffset().total_seconds() // 60),
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        return result["data"]

    async def get_sensors(self) -> list[dict[str, Any]]:
        async with self._lock:
            await self._request_locked(REQUEST_SETUP_START, {"kindSetup": 1})
            try:
                result = await self._request_locked(REQUEST_SENSOR_LIST)
            finally:
                try:
                    await self._request_locked(REQUEST_SETUP_END, {"kindSetup": 1})
                except DoorphoneError:
                    _LOGGER.debug("Failed to end sensor list session", exc_info=True)
        return result["data"]["sensors"]

    async def set_arm_mode(self, mode: int) -> None:
        if mode not in (ARM_MODE_DISARMED, ARM_MODE_HOME, ARM_MODE_AWAY):
            raise ValueError(mode)
        last_error: DoorphoneError | None = None
        for attempt in range(1, SET_ARM_RETRIES + 1):
            try:
                await self._request(REQUEST_SET_ARM_MODE, {"armMode": mode})
                return
            except DoorphoneError as err:
                last_error = err
                _LOGGER.warning("Setting arm mode %s failed (attempt %s/%s): %s", mode, attempt, SET_ARM_RETRIES, err)
                await asyncio.sleep(1)
        assert last_error is not None
        raise last_error
