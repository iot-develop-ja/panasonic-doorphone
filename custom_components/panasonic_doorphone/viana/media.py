"""Media-path helpers: RTP framing, the repeating-XOR layer, the challenge response,
H.264 (RFC 6184) depacketization and G.711 A-law.

Constants and wire layout follow jethac/panasonic-doorphone-connect (MIT), see NOTICE.
"""
from __future__ import annotations

import struct

RTP_HEADER_LEN = 12
CHALLENGE_LEN = 56
KEEPALIVE_SSRC = 0x8691A780
HANDSET_MARK = 0x3  # RTP CC nibble the official app (6.8) sets on keepalives and challenge responses
ANNEX_B_START = b"\x00\x00\x00\x01"


# --- XOR layer ---------------------------------------------------------------------

def xor_payload(packet: bytes, xor_data: bytes, offset: int = RTP_HEADER_LEN) -> bytes:
    """Apply the repeating 8-byte XOR to ``packet[offset:]``. It is its own inverse."""
    if len(xor_data) != 8:
        raise ValueError("xor_data must be 8 bytes")
    if offset >= len(packet):
        return bytes(packet)
    head = bytes(packet[:offset])
    body = bytes(packet[offset:])
    key = (xor_data * (len(body) // 8 + 1))[: len(body)]
    return head + bytes(a ^ b for a, b in zip(body, key))


# --- RTP ---------------------------------------------------------------------------

def payload_offset(packet: bytes) -> int | None:
    if len(packet) < RTP_HEADER_LEN:
        return None
    offset = RTP_HEADER_LEN + (packet[0] & 0x0F) * 4
    return offset if len(packet) >= offset else None


class RtpSender:
    """Builds outbound RTP packets (no CSRC, no extension, no padding)."""

    def __init__(self, payload_type: int, ssrc: int, first_byte: int = 0x80) -> None:
        self.payload_type = payload_type
        self.ssrc = ssrc
        self.first_byte = first_byte
        self.seq = 0
        self.timestamp = 0

    def build(self, payload: bytes, timestamp_step: int) -> bytes:
        header = struct.pack(
            "!BBHII", self.first_byte, self.payload_type & 0x7F, self.seq, self.timestamp, self.ssrc
        )
        self.seq = (self.seq + 1) & 0xFFFF
        self.timestamp = (self.timestamp + timestamp_step) & 0xFFFFFFFF
        return header + payload


def build_keepalive(payload_type: int, ssrc: int = KEEPALIVE_SSRC, first_byte: int = 0x40 | HANDSET_MARK) -> bytes:
    """The 12-byte RTP-header-only packet the handset sends to open the media flow."""
    return struct.pack("!BBHII", first_byte, payload_type & 0x7F, 0, 0, ssrc)


# --- challenge ---------------------------------------------------------------------

def is_challenge(wire_packet: bytes) -> bool:
    """A 56-byte packet with the X bit (0x10) of byte 0 set. Checked before un-XORing."""
    return len(wire_packet) == CHALLENGE_LEN and bool(wire_packet[0] & 0x10)


def build_challenge_response(wire_challenge: bytes, auth_a: bytes, auth_b: bytes) -> bytes:
    if len(wire_challenge) != CHALLENGE_LEN:
        raise ValueError("challenge must be 56 bytes")
    if len(auth_a) != 8 or len(auth_b) != 8:
        raise ValueError("auth keys must be 8 bytes")
    key = bytes(a ^ b for a, b in zip(auth_a, auth_b))
    head = bytearray(wire_challenge[:16])
    head[0] = (head[0] & 0xF0) | HANDSET_MARK
    body = bytes(byte ^ key[i & 7] for i, byte in enumerate(wire_challenge[16:]))
    return bytes(head) + body + b"\x01\x00"


# --- H.264 -------------------------------------------------------------------------

class H264Depacketizer:
    """RFC 6184: single NAL (1-23), STAP-A (24) and FU-A (28) into Annex B NAL units."""

    def __init__(self) -> None:
        self._fua = bytearray()
        self._in_fua = False

    def _reset(self) -> None:
        self._fua.clear()
        self._in_fua = False

    def push(self, payload: bytes) -> list[bytes]:
        if not payload:
            return []
        nal_type = payload[0] & 0x1F
        if 1 <= nal_type <= 23:
            self._reset()
            return [ANNEX_B_START + payload]
        if nal_type == 24:
            self._reset()
            out: list[bytes] = []
            body = payload[1:]
            index = 0
            while index + 2 <= len(body):
                size = int.from_bytes(body[index : index + 2], "big")
                index += 2
                if index + size > len(body):
                    break
                out.append(ANNEX_B_START + body[index : index + size])
                index += size
            return out
        if nal_type == 28:
            if len(payload) < 2:
                return []
            indicator, header = payload[0], payload[1]
            if header & 0x80:
                self._fua = bytearray([(indicator & 0xE0) | (header & 0x1F)])
                self._in_fua = True
            if not self._in_fua:
                return []
            self._fua.extend(payload[2:])
            if header & 0x40:
                nal = ANNEX_B_START + bytes(self._fua)
                self._reset()
                return [nal]
            return []
        return []


# --- G.711 A-law -------------------------------------------------------------------

_SEG_END = (0x1F, 0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF)


def alaw_to_pcm16(alaw: int) -> int:
    value = alaw ^ 0x55
    magnitude = (value & 0x0F) << 4
    segment = (value & 0x70) >> 4
    if segment == 0:
        magnitude += 8
    elif segment == 1:
        magnitude += 0x108
    else:
        magnitude = (magnitude + 0x108) << (segment - 1)
    return magnitude if value & 0x80 else -magnitude


def pcm16_to_alaw(sample: int) -> int:
    sample = max(-32768, min(32767, sample)) >> 3
    if sample >= 0:
        mask, magnitude = 0xD5, sample
    else:
        mask, magnitude = 0x55, -sample - 1
    magnitude = max(magnitude, 0)
    segment = next((i for i, end in enumerate(_SEG_END) if magnitude <= end), 8)
    if segment >= 8:
        return 0x7F ^ mask
    mantissa = (magnitude >> 1) & 0x0F if segment < 2 else (magnitude >> segment) & 0x0F
    return ((segment << 4) | mantissa) ^ mask


def pcma_decode(data: bytes) -> list[int]:
    return [alaw_to_pcm16(b) for b in data]


def pcma_encode(samples: list[int] | tuple[int, ...]) -> bytes:
    return bytes(pcm16_to_alaw(s) for s in samples)
