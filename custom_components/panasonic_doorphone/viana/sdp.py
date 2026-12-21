"""Minimal SDP handling for the VIANA call-setup flow.

The base answers a monitor request with an SDP that carries, per media block, the RTP
port and Panasonic's ``a=key-mgmt:`` lines (the per-call XOR key and challenge secrets).
Protocol layout follows jethac/panasonic-doorphone-connect (MIT), see NOTICE.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field

AUDIO = "audio"
VIDEO = "video"


class SdpError(Exception):
    pass


@dataclass
class MediaSection:
    kind: str
    port: int
    payload_type: int
    pairing_id: int | None = None
    xor_data: bytes | None = field(default=None, repr=False)
    xor_auth_a: bytes | None = field(default=None, repr=False)
    xor_auth_b: bytes | None = field(default=None, repr=False)


@dataclass
class Sdp:
    connection_ip: str | None
    media: list[MediaSection]

    @property
    def audio(self) -> MediaSection | None:
        return next((m for m in self.media if m.kind == AUDIO), None)

    @property
    def video(self) -> MediaSection | None:
        return next((m for m in self.media if m.kind == VIDEO), None)


def _decode_key(value: str) -> bytes | None:
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw[:8] if len(raw) >= 8 else None


def parse(text: str) -> Sdp:
    connection_ip: str | None = None
    media: list[MediaSection] = []
    current: MediaSection | None = None
    for raw_line in text.replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        prefix = line[:2]
        if prefix == "c=":
            parts = line[2:].split()
            if len(parts) >= 3:
                connection_ip = parts[2]
        elif prefix == "m=":
            if current is not None:
                media.append(current)
                current = None
            parts = line[2:].split()
            if len(parts) < 4 or parts[0] not in (AUDIO, VIDEO):
                continue
            try:
                port = int(parts[1])
                payload_type = int(parts[3])
            except ValueError as err:
                raise SdpError(f"bad m= line: {line!r}") from err
            current = MediaSection(kind=parts[0], port=port, payload_type=payload_type)
        elif prefix == "a=" and current is not None:
            attribute = line[2:]
            if not attribute.startswith("key-mgmt:"):
                continue
            pieces = attribute[len("key-mgmt:") :].split(None, 1)
            if len(pieces) < 2:
                continue
            name, value = pieces[0], pieces[1].strip()
            if name == "pairingId":
                try:
                    current.pairing_id = int(value, 16)
                except ValueError:
                    current.pairing_id = None
            elif name == "xorData":
                current.xor_data = _decode_key(value)
            elif name == "xorAuthA":
                current.xor_auth_a = _decode_key(value)
            elif name == "xorAuthB":
                current.xor_auth_b = _decode_key(value)
    if current is not None:
        media.append(current)
    return Sdp(connection_ip=connection_ip, media=media)


def build_phone_offer(local_ip: str, audio_port: int, video_port: int) -> str:
    """The offer a handset sends with a monitor request: receive video, send/receive audio."""
    return (
        "v=0\r\n"
        f"o=mobile 0 0 IN IP4 {local_ip}\r\n"
        "s=\r\n"
        f"c=IN IP4 {local_ip}\r\n"
        "t=0 0\r\n"
        f"m=video {video_port} RTP/AVP 97\r\n"
        "a=rtpmap:97 H264/90000\r\n"
        "a=imageattr:97 recv [x=800,y=480,fps=150],[x=640,y=480,fps=60],"
        "[x=640,y=360,fps=150],[x=320,y=240,fps=100],[x=320,y=184,fps=150]\r\n"
        "a=recvonly\r\n"
        f"m=audio {audio_port} RTP/AVP 8\r\n"
        "a=rtpmap:8 PCMA/8000\r\n"
        "a=ptime:20\r\n"
        "a=sendrecv\r\n"
    )
