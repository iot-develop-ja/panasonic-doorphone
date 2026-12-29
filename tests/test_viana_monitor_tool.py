import asyncio
import importlib.util
import json
import os
import sqlite3
import stat
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

from custom_components.panasonic_doorphone.viana.capture import Capture, parse_sps_resolution
from custom_components.panasonic_doorphone.viana.channel import KickChannel
from custom_components.panasonic_doorphone.viana.kick import KickEnvelope

TOOL = Path(__file__).resolve().parents[1] / "tools" / "viana_monitor.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("viana_monitor_tool", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- argument gating ------------------------------------------------------------------
def test_connect_requires_explicit_confirmation(tool, capsys):
    with pytest.raises(SystemExit):
        tool.parse_args(["--connect", "10", "--base-ip", "192.0.2.1"])
    assert "i-confirm-the-intercom-will-start-a-call" in capsys.readouterr().err


def test_connect_needs_an_address_and_a_sane_duration(tool):
    with pytest.raises(SystemExit):
        tool.parse_args(["--connect", "10", tool.CONFIRM_FLAG])
    with pytest.raises(SystemExit):
        tool.parse_args(["--connect", "600", tool.CONFIRM_FLAG, "--base-ip", "192.0.2.1"])
    args = tool.parse_args(["--connect", "10", tool.CONFIRM_FLAG, "--base-ip", "192.0.2.1"])
    assert args.connect == 10 and args.confirmed


def test_get_state_needs_no_confirmation(tool):
    assert tool.parse_args(["--get-state"]).get_state is True


def test_modes_are_exclusive(tool):
    with pytest.raises(SystemExit):
        tool.parse_args(["--get-state", "--connect", "5", tool.CONFIRM_FLAG, "--base-ip", "192.0.2.1"])


# --- output never carries values -------------------------------------------------------
def test_describe_hides_values_except_the_allow_list(tool):
    envelope = KickEnvelope(
        root="notice",
        command="kick",
        kind=1,
        result_code=0,
        tags=["command"],
        params={"JSON": json.dumps({"response": "getState", "result": True, "token": "SECRET-VALUE", "attr": {"id": "SECRET-ID", "list": [1, 2]}})},
    )
    text = json.dumps(tool.describe_envelope(envelope))
    assert "SECRET" not in text
    assert '"response": "getState"' in text and '"result": true' in text
    assert "list[2]" in text


def test_base_id_is_read_from_the_app_database(tool, tmp_path):
    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    conn = sqlite3.connect(db_dir / "securitysettings.db")
    conn.execute("create table baseinfo (viana_id text, own_mac_address text)")
    conn.execute("insert into baseinfo values ('', 'x')")
    conn.execute("insert into baseinfo values ('1234567890123456', 'x')")
    conn.commit()
    conn.close()
    assert tool.read_base_viana_id(tmp_path) == "1234567890123456"


# --- capture ---------------------------------------------------------------------------
class BitWriter:
    def __init__(self):
        self.bits = []

    def u(self, value, count):
        self.bits += [(value >> (count - 1 - i)) & 1 for i in range(count)]

    def ue(self, value):
        value += 1
        length = value.bit_length()
        self.bits += [0] * (length - 1) + [(value >> (length - 1 - i)) & 1 for i in range(length)]

    def bytes(self):
        bits = self.bits + [1]
        bits += [0] * (-len(bits) % 8)
        return bytes(int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8))


def make_sps(width_mbs, height_mbs, crop_bottom=0):
    w = BitWriter()
    w.u(66, 8)
    w.u(0xC0, 8)
    w.u(30, 8)
    w.ue(0)       # sps id
    w.ue(0)       # log2_max_frame_num_minus4
    w.ue(2)       # poc type
    w.ue(1)       # max ref frames
    w.u(0, 1)     # gaps
    w.ue(width_mbs - 1)
    w.ue(height_mbs - 1)
    w.u(1, 1)     # frame_mbs_only
    w.u(1, 1)     # direct_8x8
    if crop_bottom:
        w.u(1, 1)
        w.ue(0), w.ue(0), w.ue(0), w.ue(crop_bottom)
    else:
        w.u(0, 1)
    w.u(0, 1)     # vui
    return bytes([0x67]) + w.bytes()


def test_sps_resolution():
    assert parse_sps_resolution(make_sps(40, 30)) == (640, 480)
    assert parse_sps_resolution(make_sps(40, 31, crop_bottom=8)) == (640, 480)
    assert parse_sps_resolution(b"\x65\x88") is None
    assert parse_sps_resolution(b"\x67") is None


def test_capture_counts_frames_and_keeps_files_private(tmp_path):
    cap = Capture(tmp_path / "caps", "t1")
    cap.on_nal(make_sps(40, 30))
    cap.on_nal(b"\x68\xce")
    cap.on_nal(b"\x65\x88\x84")        # IDR slice, first_mb_in_slice = 0
    cap.on_nal(b"\x41\x9a\x00")        # P slice, first_mb_in_slice = 0
    cap.on_nal(b"\x41\x1a\x00")        # P slice continuing a frame
    cap.on_audio(b"\xd5" * 160)
    cap.close()
    summary = cap.summary()
    assert summary["resolution"] == "640x480"
    assert summary["video_frames"] == 2
    assert summary["nal_types"] == {1: 2, 5: 1, 7: 1, 8: 1}
    assert summary["audio_seconds"] == 0.0 and summary["audio_bytes"] == 160
    assert stat.S_IMODE(os.stat(tmp_path / "caps").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(cap.video_path).st_mode) == 0o600
    assert cap.video_path.read_bytes().startswith(b"\x00\x00\x00\x01\x67")


# --- kick channel ----------------------------------------------------------------------
class FakeWs:
    def __init__(self, frames):
        self._frames = frames
        self.sent = []
        self.closed = False

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for delay, text in self._frames:
            await asyncio.sleep(delay)
            yield SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=text)

    async def send_str(self, text):
        self.sent.append(text)

    async def close(self):
        self.closed = True


def notice(body="<command>kick</command>"):
    return f"<notice>{body}</notice>"


async def test_channel_dispatches_and_waits():
    ws = FakeWs([(0.01, notice()), (0.02, "not xml"), (0.02, notice("<command>auth</command><resultCode>0</resultCode>"))])
    channel = KickChannel(ws)
    seen = []
    channel.add_handler(seen.append)
    channel.start()
    envelope = await channel.wait_for(lambda e: e.result_code == 0, 2)
    assert envelope is not None and envelope.command == "auth"
    await channel.send("hello")
    assert ws.sent == ["hello"]
    assert [e.command for e in seen] == ["kick", "auth"]
    await channel.close()
    assert ws.closed


async def test_wait_for_times_out_with_none():
    channel = KickChannel(FakeWs([(5, notice())]))
    channel.start()
    assert await channel.wait_for(lambda e: False, 0.05) is None
    await channel.close()


async def test_a_failing_handler_does_not_stop_the_reader():
    ws = FakeWs([(0.01, notice()), (0.01, notice("<command>second</command>"))])
    channel = KickChannel(ws)

    def boom(_):
        raise RuntimeError("x")

    channel.add_handler(boom)
    channel.start()
    envelope = await channel.wait_for(lambda e: e.command == "second", 2)
    assert envelope is not None
    await channel.close()


async def test_disconnect_is_sent_even_when_the_base_never_answers(tool, tmp_path, monkeypatch):
    viana = tool.load_viana()
    sent = []

    class FakeChannel:
        def add_handler(self, handler):
            pass

        async def send(self, text):
            sent.append(text)

        async def close(self):
            pass

    async def fake_open(_viana, _session, _args):
        return FakeChannel()

    class FakeSession:
        active = False
        video = audio = None

        def __init__(self, send_kick, *a, **k):
            self._send = send_kick

        def handle_kick(self, envelope):
            pass

        async def start(self):
            await self._send(viana.calls.build_monitor_connect(1, "BASE", 1, 1, "v=0"))
            raise viana.MonitorError("the base did not answer the connect request")

    monkeypatch.setattr(tool, "open_channel", fake_open)
    monkeypatch.setattr(viana, "MonitorSession", FakeSession)
    monkeypatch.setattr(tool, "read_base_viana_id", lambda _dir: "BASE")
    args = tool.parse_args(["--connect", "5", tool.CONFIRM_FLAG, "--local-ip", "192.0.2.9", "--out-dir", str(tmp_path / "caps")])
    assert await tool.run_connect(viana, args) == 1
    assert '"request": "connect"' in sent[0]
    assert any('"request": "disconnect"' in text for text in sent[1:])


def test_capture_counts_annex_b_units(tmp_path):
    cap = Capture(tmp_path, "annexb")
    start = b"\x00\x00\x00\x01"
    cap.on_nal(start + make_sps(40, 30))
    cap.on_nal(start + b"\x65\x88\x84")
    cap.close()
    assert cap.summary()["video_frames"] == 1
    assert cap.summary()["resolution"] == "640x480"
    assert cap.video_path.read_bytes().count(start + start) == 0


def test_format_call_state_keeps_only_names_and_flags(tool):
    payload = {"request": "notifyState", "attr": {"callStateArray": [
        {"smartPNo": 1, "mainCall": {"deviceName": "door", "deviceNo": 1, "isRingSetting": True}, "subCallArray": []},
        {"smartPNo": 2, "mainCall": {}, "subCallArray": [{"deviceName": "nwcam", "deviceNo": 1, "isRingSetting": False}]},
    ]}}
    assert tool.format_call_state(payload) == "1:door1 ringing 2:-+nwcam1"
    assert tool.format_call_state({"attr": {}}) is None
