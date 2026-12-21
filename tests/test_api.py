import json
from unittest.mock import patch

import pytest

from custom_components.panasonic_doorphone import api as api_module
from custom_components.panasonic_doorphone.api import DoorphoneApi, DoorphoneConnectionError, DoorphoneError


class FakeResponse:
    def __init__(self, body, status=200):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return json.dumps(self._body)


class FakeSession:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def post(self, url, data, headers, timeout):
        self.calls.append((url.rsplit("/", 1)[1], data.decode()))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)


@pytest.fixture(autouse=True)
def no_sleep():
    async def _sleep(_):
        return None

    with patch.object(api_module.asyncio, "sleep", _sleep):
        yield


def request_body(call):
    return json.loads(call[1].split("&request=", 1)[1])


async def test_get_home_info_polls_until_done():
    session = FakeSession(
        [
            {"result": 0, "detail": ""},
            {"result": 1, "detail": "pending"},
            {"data": {"data201": {"armMode": 2}}, "result": 0},
        ]
    )
    data = await DoorphoneApi(session, "192.0.2.1", "dev@1").get_home_info()
    assert data["data201"]["armMode"] == 2
    assert [c[0] for c in session.calls] == ["devm_request.cgi", "devm_confirm_result.cgi", "devm_confirm_result.cgi"]
    assert session.calls[0][1].startswith("sipnum=dev@1&request=")
    assert request_body(session.calls[0])["request"] == 105
    assert request_body(session.calls[0])["inHouse"] is True


async def test_set_arm_mode_sends_mode():
    session = FakeSession([{"result": 0}, {"result": 0}])
    await DoorphoneApi(session, "192.0.2.1", "dev@1").set_arm_mode(1)
    body = request_body(session.calls[0])
    assert body["request"] == 202
    assert body["data"] == {"armMode": 1}


async def test_set_arm_mode_retries_then_succeeds():
    session = FakeSession([{"result": 5}, {"result": 0}, {"result": 0}])
    await DoorphoneApi(session, "192.0.2.1", "dev@1").set_arm_mode(0)
    assert len(session.calls) == 3


async def test_set_arm_mode_gives_up_after_retries():
    session = FakeSession([{"result": 5}] * 3)
    with pytest.raises(DoorphoneError):
        await DoorphoneApi(session, "192.0.2.1", "dev@1").set_arm_mode(2)


async def test_set_arm_mode_rejects_invalid_value():
    with pytest.raises(ValueError):
        await DoorphoneApi(FakeSession([]), "192.0.2.1", "dev@1").set_arm_mode(9)


async def test_get_sensors_runs_setup_sequence():
    session = FakeSession(
        [
            {"result": 0}, {"result": 0},
            {"result": 0}, {"data": {"sensors": [{"deviceNo": 71}]}, "result": 0},
            {"result": 0}, {"result": 0},
        ]
    )
    sensors = await DoorphoneApi(session, "192.0.2.1", "dev@1").get_sensors()
    assert sensors == [{"deviceNo": 71}]
    codes = [request_body(c)["request"] for c in session.calls if c[0] == "devm_request.cgi"]
    assert codes == [5, 402, 6]


async def test_connection_error_is_wrapped():
    import aiohttp

    session = FakeSession([aiohttp.ClientConnectionError("boom")])
    with pytest.raises(DoorphoneConnectionError):
        await DoorphoneApi(session, "192.0.2.1", "dev@1").get_home_info()


async def test_busy_result_raises_busy_error():
    from custom_components.panasonic_doorphone.api import DoorphoneBusyError

    session = FakeSession([{"result": 0}, {"result": 100}])
    with pytest.raises(DoorphoneBusyError):
        await DoorphoneApi(session, "192.0.2.1", "dev@1").get_home_info()


async def test_busy_first_response_raises_busy_error():
    from custom_components.panasonic_doorphone.api import DoorphoneBusyError

    session = FakeSession([{"result": 100}])
    with pytest.raises(DoorphoneBusyError):
        await DoorphoneApi(session, "192.0.2.1", "dev@1").get_home_info()
