"""Write a monitor session's decoded media to disk and summarize it (resolution, frame count)."""
from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

START_CODE = b"\x00\x00\x00\x01"


def _unescape(rbsp: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for byte in rbsp:
        if zeros >= 2 and byte == 3:
            zeros = 0
            continue
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


class _Bits:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def bit(self) -> int:
        if self._pos >= len(self._data) * 8:
            raise ValueError("out of bits")
        value = (self._data[self._pos >> 3] >> (7 - (self._pos & 7))) & 1
        self._pos += 1
        return value

    def bits(self, count: int) -> int:
        value = 0
        for _ in range(count):
            value = (value << 1) | self.bit()
        return value

    def ue(self) -> int:
        zeros = 0
        while self.bit() == 0:
            zeros += 1
            if zeros > 32:
                raise ValueError("bad exp-golomb")
        return (1 << zeros) - 1 + (self.bits(zeros) if zeros else 0)

    def se(self) -> int:
        value = self.ue()
        return (value + 1) // 2 if value % 2 else -(value // 2)


_HIGH_PROFILES = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}


def parse_sps_resolution(nal: bytes) -> tuple[int, int] | None:
    """(width, height) in pixels from an SPS NAL (header byte included), or None if unparseable."""
    if not nal or nal[0] & 0x1F != 7:
        return None
    try:
        r = _Bits(_unescape(nal[1:]))
        profile = r.bits(8)
        r.bits(8)
        r.bits(8)
        r.ue()
        chroma_format = 1
        if profile in _HIGH_PROFILES:
            chroma_format = r.ue()
            if chroma_format == 3:
                r.bit()
            r.ue()
            r.ue()
            r.bit()
            if r.bit():
                for index in range(8 if chroma_format != 3 else 12):
                    if r.bit():
                        last = 8
                        for _ in range(16 if index < 6 else 64):
                            last = (last + r.se()) % 256 or last
                            if last == 0:
                                break
        r.ue()
        poc_type = r.ue()
        if poc_type == 0:
            r.ue()
        elif poc_type == 1:
            r.bit()
            r.se()
            r.se()
            for _ in range(r.ue()):
                r.se()
        r.ue()
        r.bit()
        width_mbs = r.ue() + 1
        height_map_units = r.ue() + 1
        frame_mbs_only = r.bit()
        if not frame_mbs_only:
            r.bit()
        r.bit()
        crop = (0, 0, 0, 0)
        if r.bit():
            crop = (r.ue(), r.ue(), r.ue(), r.ue())
    except ValueError:
        return None
    sub_w, sub_h = (2, 2) if chroma_format in (1,) else (2, 1) if chroma_format == 2 else (1, 1)
    unit_y = sub_h * (2 - frame_mbs_only)
    width = width_mbs * 16 - sub_w * (crop[0] + crop[1])
    height = (2 - frame_mbs_only) * height_map_units * 16 - unit_y * (crop[2] + crop[3])
    return width, height


@dataclass
class Capture:
    out_dir: Path
    stamp: str
    nal_types: Counter = field(default_factory=Counter)
    frames: int = 0
    resolution: tuple[int, int] | None = None
    audio_bytes: int = 0
    video_bytes: int = 0

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir).expanduser()
        self.out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.out_dir, 0o700)
        self.video_path = self.out_dir / f"{self.stamp}.h264"
        self.audio_path = self.out_dir / f"{self.stamp}.alaw"
        self._video = open(os.open(self.video_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")
        self._audio = open(os.open(self.audio_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")

    def on_nal(self, nal: bytes) -> None:
        # the depacketizer hands over Annex B units; the header byte follows the start code
        nal = nal.removeprefix(START_CODE)
        if not nal:
            return
        nal_type = nal[0] & 0x1F
        self.nal_types[nal_type] += 1
        if nal_type == 7 and self.resolution is None:
            self.resolution = parse_sps_resolution(nal)
        if nal_type in (1, 5) and len(nal) > 1 and nal[1] & 0x80:  # first_mb_in_slice == 0
            self.frames += 1
        self._video.write(START_CODE + nal)
        self.video_bytes += len(START_CODE) + len(nal)

    def on_audio(self, payload: bytes) -> None:
        self._audio.write(payload)
        self.audio_bytes += len(payload)

    def close(self) -> None:
        self._video.close()
        self._audio.close()

    def summary(self) -> dict:
        return {
            "video_file": str(self.video_path),
            "video_bytes": self.video_bytes,
            "video_frames": self.frames,
            "nal_types": dict(sorted(self.nal_types.items())),
            "resolution": f"{self.resolution[0]}x{self.resolution[1]}" if self.resolution else None,
            "audio_file": str(self.audio_path),
            "audio_bytes": self.audio_bytes,
            "audio_seconds": round(self.audio_bytes / 8000, 1),
        }
