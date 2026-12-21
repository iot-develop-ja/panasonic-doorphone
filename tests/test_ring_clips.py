import asyncio
import base64
import os

from custom_components.panasonic_doorphone.viana import clips, media
from custom_components.panasonic_doorphone.viana.kick import KickEnvelope
from custom_components.panasonic_doorphone.viana.ring import RingRecorder
from custom_components.panasonic_doorphone.viana.rtp_session import MediaReceiver

from .test_camera import h264_nals
from .test_viana_media import FakeTransport


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def offer(key: bytes) -> str:
    return (
        "v=0\r\no=baseset 0 0 IN IP4 192.0.2.1\r\nc=IN IP4 192.0.2.1\r\nt=0 0\r\n"
        "m=video 40000 RTP/AVP 97\r\na=key-mgmt:pairingId 1e00acfc\r\n"
        f"a=key-mgmt:xorData {b64(key)}\r\na=key-mgmt:xorAuthA {b64(os.urandom(8))}\r\na=key-mgmt:xorAuthB {b64(os.urandom(8))}\r\n"
        "a=rtpmap:97 H264/90000\r\na=sendonly\r\n"
    )


async def test_ring_recorder_collects_the_pushed_video():
    key = os.urandom(8)
    done: list[list[bytes]] = []
    holder = {}

    async def endpoint(factory):
        receiver = factory()
        transport = FakeTransport()
        receiver.connection_made(transport)
        holder["receiver"], holder["transport"] = receiver, transport
        return transport, receiver

    recorder = RingRecorder(done.append, max_seconds=5, idle_seconds=0.3, endpoint_factory=endpoint)
    assert not recorder.handle_kick(KickEnvelope(root="notice", command="kick", params={}))
    assert recorder.handle_kick(KickEnvelope(root="notice", command="kick", params={"SDP": offer(key)}))
    assert not recorder.handle_kick(KickEnvelope(root="notice", command="kick", params={"SDP": offer(key)}))
    await asyncio.sleep(0.05)
    receiver, transport = holder["receiver"], holder["transport"]
    assert transport.sent and transport.sent[0][0][0] == 0x43 and transport.sent[0][1] == ("192.0.2.1", 40000)

    nal = b"\x65" + b"\x00" * 10
    packet = media.xor_payload(media.RtpSender(97, 0x1E00ACFC).build(nal, 3000), key)
    receiver.datagram_received(packet, ("192.0.2.1", 40000))
    await asyncio.wait_for(recorder._task, 5)
    assert done == [[b"\x00\x00\x00\x01" + nal]]
    assert transport.closed


async def test_ring_recorder_ignores_offers_without_keys():
    text = "v=0\r\nc=IN IP4 192.0.2.1\r\nm=video 40000 RTP/AVP 97\r\na=rtpmap:97 H264/90000\r\n"
    recorder = RingRecorder(lambda nals: None)
    assert not recorder.handle_kick(KickEnvelope(root="notice", command="kick", params={"SDP": text}))


def test_save_clip_writes_mp4_and_jpeg_and_keeps_the_newest(tmp_path):
    nals = h264_nals()
    for stem in ("a", "b", "c"):
        mp4, jpeg = clips.save_clip(nals, tmp_path, stem, keep=2)
    assert mp4 is not None and mp4.stat().st_size > 0 and jpeg[:2] == b"\xff\xd8"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.jpg", "b.mp4", "c.jpg", "c.mp4"]


def test_save_clip_with_garbage_makes_no_mp4(tmp_path):
    mp4, jpeg = clips.save_clip([b"\x00\x00\x00\x01\x09\x10"], tmp_path, "x", keep=5)
    assert mp4 is None and jpeg is None


class FakeManager:
    connected = True

    def __init__(self):
        self.handlers, self.sent, self.published = [], [], []

    def add_notice_handler(self, handler):
        self.handlers.append(handler)
        return lambda: self.handlers.remove(handler)

    async def async_send(self, text):
        self.sent.append(text)

    def publish(self, kind):
        self.published.append(kind)


async def test_service_saves_a_ring_clip_and_publishes_it(hass, tmp_path):
    from pathlib import Path

    from custom_components.panasonic_doorphone.stream import MonitorService

    manager = FakeManager()
    service = MonitorService(hass, manager, "192.0.2.1", "1" * 16, "23", "aabbccddeeff", clip_dir=Path(tmp_path))
    await service._on_clip(h264_nals())
    assert service.last_image[:2] == b"\xff\xd8"
    assert service.last_clip is not None and service.last_clip.exists()
    assert manager.published == ["clip"]


async def test_service_records_a_ring_offer_without_replying(hass, tmp_path):
    from pathlib import Path

    from custom_components.panasonic_doorphone.stream import MonitorService

    manager = FakeManager()
    service = MonitorService(hass, manager, "192.0.2.1", "1" * 16, "23", "aabbccddeeff", clip_dir=Path(tmp_path))
    started = []
    service._recorder.handle_kick = lambda envelope: started.append(envelope) or True
    service._on_notice(KickEnvelope(root="notice", command="kick", kick_id=0xAB, params={"SDP": "x"}))
    await hass.async_block_till_done()
    assert len(started) == 1 and manager.sent == []


def test_is_door_ring_tells_the_door_from_a_sensor_camera():
    import json

    from custom_components.panasonic_doorphone.viana.ring import is_door_ring

    def notice(name, ringing):
        payload = {"request": "notifyState", "attr": {"callStateArray": [{"mainCall": {"deviceName": name, "isRingSetting": ringing}}]}}
        return KickEnvelope(root="notice", command="kick", params={"JSON": json.dumps(payload)})

    assert is_door_ring(notice("door", True))
    assert not is_door_ring(notice("door", False))
    assert not is_door_ring(notice("nwcam", False))
    assert not is_door_ring(KickEnvelope(root="notice", command="kick", params={}))


async def test_default_clip_dir_uses_the_local_media_dir(hass):
    from pathlib import Path

    from custom_components.panasonic_doorphone import default_clip_dir

    hass.config.media_dirs = {"local": "/media"}
    assert default_clip_dir(hass, None) == Path("/media/doorphone")
    assert default_clip_dir(hass, "/mnt/share/doorphone") == Path("/mnt/share/doorphone")
    hass.config.media_dirs = {}
    assert default_clip_dir(hass, None) == Path(hass.config.path("media")) / "doorphone"
