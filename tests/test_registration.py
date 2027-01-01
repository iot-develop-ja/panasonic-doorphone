"""Offline pairing tests."""

import re
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

from custom_components.panasonic_doorphone import registration as reg


@pytest.mark.parametrize("ready,size,slot", [(False,16,21), (True,15,21), (True,16,29), (True,16,28)])
async def test_register(ready, size, slot):
    backend = Mock(spec=reg.Backend)
    identity = reg.Identity("0" * size, bytes(1))
    backend.mint.return_value = identity
    backend.message.return_value = slot
    host = "192.0.2.1"
    with patch.object(reg, "discover", AsyncMock(return_value=ready)):
        result = reg.register(host, "dummy", backend=backend, app_credentials=bytes(1))
        if not ready or size != 16 or slot == 29:
            with pytest.raises(reg.PairingError):
                await result
            assert len(backend.mock_calls) == (0 if not ready else 1 if size != 16 else 2)
            return
        device = await result
    mac = device.split("@")[0]
    assert re.fullmatch("[a-f0-9]{12}", mac)
    assert device == mac + "@" + identity.display_id
    assert backend.mock_calls == [
        call.mint(bytes(1)), call.message(host, mac), call.start_register(host, slot, mac),
        call.login107(host, device, "dummy"), call.bind108(host, device, identity),
    ]
