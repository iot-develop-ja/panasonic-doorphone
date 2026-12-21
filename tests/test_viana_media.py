import asyncio
import base64
import json
import os
import struct

import pytest

from custom_components.panasonic_doorphone.viana import calls, media, sdp
from custom_components.panasonic_doorphone.viana.kick import parse
from custom_components.panasonic_doorphone.viana.monitor import MonitorError, MonitorSession
from custom_components.panasonic_doorphone.viana.rtp_session import MediaReceiver


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def make_base_sdp(keys: dict, ip="192.0.2.10", video_port=40000, audio_port=40002) -> str:
    def block(kind, port, pt, rtpmap, k):
        return (
            f"m={kind} {port} RTP/AVP {pt}\r\n"
            "a=key-mgmt:pairingId 0000abcd\r\n"
            f"a=key-mgmt:xorData {b64(k['data'])}\r\n"
            f"a=key-mgmt:xorAuthA {b64(k['a'])}\r\n"
            f"a=key-mgmt:xorAuthB {b64(k['b'])}\r\n"
            f"a=rtpmap:{pt} {rtpmap}\r\n"
            "a=sendonly\r\n"
        )

    return (
        "v=0\r\no=baseset 0 0 IN IP4 " + ip + "\r\nc=IN IP4 " + ip + "\r\nt=0 0\r\n"
        + block("video", video_port, 97, "H264/90000", keys["video"])
        + block("audio", audio_port, 8, "PCMA/8000", keys["audio"])
    )


def random_keys():
    return {k: {"data": os.urandom(8), "a": os.urandom(8), "b": os.urandom(8)} for k in ("audio", "video")}


# --- SDP ---------------------------------------------------------------------------

def test_sdp_parse_base_answer():
    keys = random_keys()
    parsed = sdp.parse(make_base_sdp(keys))
    assert parsed.connection_ip == "192.0.2.10"
    assert parsed.video.port == 40000 and parsed.video.payload_type == 97
    assert parsed.audio.port == 40002 and parsed.audio.payload_type == 8
    assert parsed.video.xor_data == keys["video"]["data"]
    assert parsed.audio.xor_auth_a == keys["audio"]["a"]
    assert parsed.audio.xor_auth_b == keys["audio"]["b"]
    assert parsed.video.pairing_id == 0xABCD


def test_sdp_tolerates_bare_lf_and_garbage_keys():
    text = "c=IN IP4 192.0.2.1\nm=video 5000 RTP/AVP 97\na=key-mgmt:xorData not-base64!!\nm=text 1 RTP/AVP 1\n"
    parsed = sdp.parse(text)
    assert parsed.video.xor_data is None
    assert parsed.audio is None


def test_sdp_offer_round_trip():
    offer = sdp.build_phone_offer("192.0.2.50", 5000, 5002)
    parsed = sdp.parse(offer)
    assert parsed.connection_ip == "192.0.2.50"
    assert (parsed.audio.port, parsed.video.port) == (5000, 5002)
    assert "a=rtpmap:97 H264/90000" in offer and "a=rtpmap:8 PCMA/8000" in offer


def test_sdp_bad_port_raises():
    with pytest.raises(sdp.SdpError):
        sdp.parse("m=video notaport RTP/AVP 97\n")


# --- XOR / RTP ---------------------------------------------------------------------

def test_xor_is_symmetric_and_keeps_the_header():
    key = os.urandom(8)
    packet = bytes(range(60))
    once = media.xor_payload(packet, key)
    assert once[:12] == packet[:12]
    assert once[12:] != packet[12:]
    assert media.xor_payload(once, key) == packet


def test_xor_short_packet_untouched():
    assert media.xor_payload(b"\x01\x02", os.urandom(8)) == b"\x01\x02"
    with pytest.raises(ValueError):
        media.xor_payload(b"x" * 20, b"short")


def test_rtp_sender_sequence_and_wrap():
    sender = media.RtpSender(8, 0x11223344)
    sender.seq = 0xFFFF
    sender.timestamp = 0xFFFFFFF0
    first = sender.build(b"abc", 160)
    second = sender.build(b"def", 160)
    assert first[:2] == b"\x80\x08"
    assert struct.unpack("!HII", first[2:12]) == (0xFFFF, 0xFFFFFFF0, 0x11223344)
    assert struct.unpack("!HII", second[2:12]) == (0, 0x90, 0x11223344)
    assert first[12:] == b"abc"


def test_payload_offset():
    assert media.payload_offset(b"\x80" + b"\x00" * 11) == 12
    assert media.payload_offset(b"\x82" + b"\x00" * 19) == 20
    assert media.payload_offset(b"\x82" + b"\x00" * 15) is None
    assert media.payload_offset(b"\x80") is None


def test_keepalive_shape():
    packet = media.build_keepalive(97)
    assert len(packet) == 12 and packet[0] == 0x41 and packet[1] == 97
    assert packet[2:8] == b"\x00" * 6


# --- challenge ---------------------------------------------------------------------

def test_challenge_response_follows_the_documented_algorithm():
    a, b = os.urandom(8), os.urandom(8)
    challenge = bytearray(os.urandom(56))
    challenge[0] = 0x90
    challenge = bytes(challenge)
    assert media.is_challenge(challenge)
    response = media.build_challenge_response(challenge, a, b)
    assert len(response) == 58
    assert response[0] == 0x91 and response[1:16] == challenge[1:16]
    key = bytes(x ^ y for x, y in zip(a, b))
    assert response[16:56] == bytes(c ^ key[i % 8] for i, c in enumerate(challenge[16:]))
    assert response[56:] == b"\x01\x00"


def test_media_is_not_a_challenge():
    assert not media.is_challenge(b"\x80" + b"\x00" * 55)
    assert not media.is_challenge(b"\x90" + b"\x00" * 20)
    with pytest.raises(ValueError):
        media.build_challenge_response(b"x" * 10, b"a" * 8, b"b" * 8)


# --- H.264 -------------------------------------------------------------------------

def test_h264_single_nal():
    nal = b"\x65" + os.urandom(20)
    assert media.H264Depacketizer().push(nal) == [media.ANNEX_B_START + nal]


def test_h264_stap_a_splits_nals():
    first, second = b"\x67" + os.urandom(5), b"\x68" + os.urandom(3)
    payload = b"\x18" + len(first).to_bytes(2, "big") + first + len(second).to_bytes(2, "big") + second
    assert media.H264Depacketizer().push(payload) == [media.ANNEX_B_START + first, media.ANNEX_B_START + second]


def test_h264_stap_a_truncated_stops():
    payload = b"\x18" + (50).to_bytes(2, "big") + b"\x67\x00"
    assert media.H264Depacketizer().push(payload) == []


def fu_a(nal_header: int, chunks: list[bytes]) -> list[bytes]:
    indicator = (nal_header & 0xE0) | 28
    out = []
    for i, chunk in enumerate(chunks):
        header = (nal_header & 0x1F) | (0x80 if i == 0 else 0) | (0x40 if i == len(chunks) - 1 else 0)
        out.append(bytes([indicator, header]) + chunk)
    return out


def test_h264_fu_a_reassembly():
    chunks = [os.urandom(10), os.urandom(10), os.urandom(4)]
    depack = media.H264Depacketizer()
    packets = fu_a(0x65, chunks)
    assert depack.push(packets[0]) == [] and depack.push(packets[1]) == []
    assert depack.push(packets[2]) == [media.ANNEX_B_START + b"\x65" + b"".join(chunks)]


def test_h264_fu_a_without_start_is_dropped_and_single_nal_resets():
    depack = media.H264Depacketizer()
    packets = fu_a(0x65, [b"aa", b"bb", b"cc"])
    assert depack.push(packets[1]) == []
    assert depack.push(packets[2]) == []
    depack.push(packets[0])
    assert depack.push(b"\x41zz") == [media.ANNEX_B_START + b"\x41zz"]
    assert depack.push(packets[2]) == []


def test_h264_ignores_empty_and_unsupported():
    depack = media.H264Depacketizer()
    assert depack.push(b"") == []
    assert depack.push(b"\x19abc") == []


# --- G.711 -------------------------------------------------------------------------

def test_alaw_known_values():
    assert media.alaw_to_pcm16(0xD5) == 8
    assert media.alaw_to_pcm16(0x55) == -8
    assert media.pcm16_to_alaw(8) == 0xD5
    assert media.pcm16_to_alaw(0) in (0xD5, 0x55)


def test_alaw_round_trip_is_close():
    for sample in range(-32000, 32000, 997):
        decoded = media.alaw_to_pcm16(media.pcm16_to_alaw(sample))
        assert abs(decoded - sample) <= max(16, abs(sample) // 16)


def test_alaw_clips():
    assert media.pcm16_to_alaw(40000) == media.pcm16_to_alaw(32767)
    assert media.pcm16_to_alaw(-40000) == media.pcm16_to_alaw(-32768)
    assert len(media.pcma_encode([0] * 160)) == 160
    assert media.pcma_decode(b"\xd5\x55") == [8, -8]


# --- kick builders -----------------------------------------------------------------

def test_connect_kick_round_trips_through_the_parser():
    offer = sdp.build_phone_offer("192.0.2.50", 5000, 5002)
    xml = calls.build_monitor_connect(0xAB, "1234567890123456", 7, 2, offer)
    env = parse(xml.replace("<request>", "<request>", 1))
    assert env.command == "kickTerminal" and env.kick_id == 0xAB and env.kind == 1
    assert env.devices == ["1234567890123456"]
    payload = env.json
    assert payload["request"] == "connect" and payload["seqNo"] == 7 and payload["inHouse"] is True
    assert payload["attr"]["connectKind"] == 2 and payload["attr"]["deviceInfo"]["deviceNo"] == 2
    assert env.params["SDP"].replace("\n", "\r\n") == offer
    assert "<kickId>000000AB</kickId>" in xml


def test_kick_cdata_escapes_terminator():
    xml = calls.build_kick("kick", 1, "1", [("JSON", "a]]>b")])
    assert parse(xml).params["JSON"] == "a]]>b"


def test_disconnect_and_get_state_and_ack():
    assert parse(calls.build_disconnect(1, "9", 3)).json["request"] == "disconnect"
    state = parse(calls.build_get_state(2, "9", 4)).json
    assert state["request"] == "getState" and state["capability"] == 255
    ack = parse(calls.build_status_ack(5, "9"))
    assert ack.command == "kick" and ack.params["status"] == "0"


def response_envelope(keys, seq_no=1, accepted=True, with_sdp=True):
    payload = json.dumps({"response": "connect", "seqNo": seq_no, "result": accepted, "reason": 0 if accepted else 5})
    params = f"<param><key>JSON</key><value><![CDATA[{payload}]]></value></param>"
    if with_sdp:
        params += f"<param><key>SDP</key><value><![CDATA[{make_base_sdp(keys)}]]></value></param>"
    return parse(f"<notice><command>kick</command><kickId>00000001</kickId><kind>1</kind>{params}</notice>")


def test_parse_connect_response():
    keys = random_keys()
    response = calls.parse_connect_response(response_envelope(keys))
    assert response.accepted and response.seq_no == 1 and response.sdp.video.port == 40000
    rejected = calls.parse_connect_response(response_envelope(keys, accepted=False, with_sdp=False))
    assert not rejected.accepted and rejected.reason == 5 and rejected.sdp is None
    other = parse(
        '<notice><command>kick</command><param><key>JSON</key><value><![CDATA[{"request":"notifyState"}]]></value></param></notice>'
    )
    assert calls.parse_connect_response(other) is None


# --- receiver ----------------------------------------------------------------------

class FakeTransport:
    def __init__(self, port=50000):
        self.sent = []
        self.closed = False
        self._port = port

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def close(self):
        self.closed = True

    def get_extra_info(self, name):
        return ("0.0.0.0", self._port)


def make_receiver(payload_type=97):
    got = []
    receiver = MediaReceiver("video", payload_type, got.append)
    transport = FakeTransport()
    receiver.connection_made(transport)
    return receiver, transport, got


async def test_receiver_keepalive_then_media():
    receiver, transport, got = make_receiver()
    receiver.keepalive_interval = 0.01
    key, a, b = os.urandom(8), os.urandom(8), os.urandom(8)
    receiver.configure(("192.0.2.10", 40000), key, a, b)
    await asyncio.sleep(0.05)
    assert len(transport.sent) >= 3
    assert all(data == media.build_keepalive(97) and addr == ("192.0.2.10", 40000) for data, addr in transport.sent)

    plain = media.RtpSender(97, 1).build(b"payload-bytes", 3000)
    receiver.datagram_received(media.xor_payload(plain, key), ("192.0.2.10", 40000))
    assert got == [b"payload-bytes"] and receiver.media_packets == 1
    receiver.close()
    assert transport.closed


async def test_receiver_answers_challenge_and_ignores_strangers():
    receiver, transport, got = make_receiver()
    key, a, b = os.urandom(8), os.urandom(8), os.urandom(8)
    receiver.configure(("192.0.2.10", 40000), key, a, b)
    transport.sent.clear()
    challenge = bytes([0x90]) + os.urandom(55)
    receiver.datagram_received(challenge, ("192.0.2.10", 40000))
    assert transport.sent[-1][0] == media.build_challenge_response(challenge, a, b)
    assert receiver.challenges == 1 and got == []

    receiver.datagram_received(media.xor_payload(media.RtpSender(97, 1).build(b"x", 1), key), ("198.51.100.9", 1))
    assert got == []
    receiver.close()


async def test_receiver_ignores_data_before_configure_and_sends_audio_out():
    receiver, transport, got = make_receiver(8)
    receiver.datagram_received(b"\x80" * 30, ("192.0.2.10", 1))
    assert got == [] and not receiver.send_payload(b"a", 160)
    key = os.urandom(8)
    receiver.configure(("192.0.2.10", 40002), key, os.urandom(8), os.urandom(8))
    assert receiver.send_payload(b"\x55" * 160, 160)
    data, addr = transport.sent[-1]
    assert addr == ("192.0.2.10", 40002)
    plain = media.xor_payload(data, key)
    assert plain[1] == 8 and plain[12:] == b"\x55" * 160
    receiver.close()


# --- monitor session ---------------------------------------------------------------

def make_session(**kwargs):
    kicks, transports = [], []
    video_nals, audio = [], []

    async def send_kick(xml):
        kicks.append(xml)

    async def endpoint(factory):
        transport = FakeTransport(50000 + len(transports))
        receiver = factory()
        receiver.connection_made(transport)
        transports.append(transport)
        return transport, receiver

    session = MonitorSession(
        send_kick, "1234567890123456", "192.0.2.50", video_nals.append, audio.append,
        endpoint_factory=endpoint, **kwargs,
    )
    return session, kicks, transports, video_nals, audio


async def test_monitor_session_full_flow():
    session, kicks, transports, video_nals, audio = make_session()
    keys = random_keys()
    task = asyncio.create_task(session.start())
    await asyncio.sleep(0.01)
    connect = parse(kicks[0])
    assert connect.json["request"] == "connect"
    offer = sdp.parse(connect.params["SDP"])
    assert (offer.audio.port, offer.video.port) == (50000, 50001) and offer.connection_ip == "192.0.2.50"

    session.handle_kick(response_envelope(keys, seq_no=connect.json["seqNo"]))
    await task
    assert session.active
    session.video.keepalive_interval = session.audio.keepalive_interval = 3600

    nal = b"\x65" + os.urandom(10)
    session.video.datagram_received(
        media.xor_payload(media.RtpSender(97, 1).build(nal, 3000), keys["video"]["data"]), ("192.0.2.10", 40000)
    )
    session.audio.datagram_received(
        media.xor_payload(media.RtpSender(8, 1).build(b"\xd5" * 160, 160), keys["audio"]["data"]), ("192.0.2.10", 40002)
    )
    assert video_nals == [media.ANNEX_B_START + nal] and audio == [b"\xd5" * 160]
    assert session.send_audio(b"\xd5" * 160)

    await session.stop()
    assert all(t.closed for t in transports) and not session.active
    assert parse(kicks[-1]).json["request"] == "disconnect"
    assert not session.send_audio(b"x")


async def test_monitor_rejected_and_timeout_clean_up():
    session, kicks, transports, *_ = make_session()
    task = asyncio.create_task(session.start())
    await asyncio.sleep(0.01)
    session.handle_kick(response_envelope(random_keys(), accepted=False, with_sdp=False))
    with pytest.raises(MonitorError, match="rejected"):
        await task
    assert all(t.closed for t in transports)

    session, kicks, transports, *_ = make_session(connect_timeout=0.02)
    with pytest.raises(MonitorError, match="did not answer"):
        await session.start()
    assert all(t.closed for t in transports) and not session.active


async def test_monitor_ignores_other_sequence_and_missing_keys():
    session, kicks, transports, *_ = make_session(connect_timeout=0.05)
    task = asyncio.create_task(session.start())
    await asyncio.sleep(0.01)
    session.handle_kick(response_envelope(random_keys(), seq_no=99))
    with pytest.raises(MonitorError):
        await task

    session, kicks, transports, *_ = make_session()
    task = asyncio.create_task(session.start())
    await asyncio.sleep(0.01)
    session.handle_kick(response_envelope(random_keys(), with_sdp=False))
    with pytest.raises(MonitorError, match="usable media"):
        await task
