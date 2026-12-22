"""Prepare and pace outbound voice for the base unit (G.711 A-law, 8 kHz, 20 ms frames).

Network-free: ``play_frames`` takes a ``send`` callable (for example
``MonitorSession.send_audio``). Which call state the base accepts voice in, and the
request that "answers" a doorbell call, are NOT settled yet; see docs/audio-send_ja.md.
"""
from __future__ import annotations

import array
import asyncio
import sys
import wave
from collections.abc import Callable, Iterable, Iterator

from . import media

SAMPLE_RATE = 8000
FRAME_SAMPLES = 160  # 20 ms
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
SILENCE = 0xD5  # A-law encoding of PCM 0


class AudioError(Exception):
    pass


def _resample_mono(samples: list[int], rate: int) -> list[int]:
    """Linear resampling to 8 kHz (voice announcements only; no anti-alias filter)."""
    if rate == SAMPLE_RATE or not samples:
        return samples
    count = max(1, round(len(samples) * SAMPLE_RATE / rate))
    out: list[int] = []
    for i in range(count):
        pos = i * rate / SAMPLE_RATE
        lo = int(pos)
        hi = min(lo + 1, len(samples) - 1)
        frac = pos - lo
        out.append(round(samples[min(lo, len(samples) - 1)] * (1 - frac) + samples[hi] * frac))
    return out


def wav_to_pcm8k(path: str) -> list[int]:
    """Read a 16-bit PCM WAV and return mono 8 kHz samples."""
    with wave.open(path, "rb") as wav:
        if wav.getsampwidth() != 2:
            raise AudioError("only 16-bit PCM WAV is supported")
        channels, rate = wav.getnchannels(), wav.getframerate()
        raw = wav.readframes(wav.getnframes())
    data = array.array("h")
    data.frombytes(raw)
    if sys.byteorder == "big":
        data.byteswap()
    if channels > 1:
        data = array.array("h", [int(sum(data[i : i + channels]) / channels) for i in range(0, len(data) - channels + 1, channels)])
    return _resample_mono(list(data), rate)


def pcm_to_frames(samples: list[int]) -> list[bytes]:
    """Encode to A-law and cut into 160-byte frames; the last one is padded with silence."""
    alaw = media.pcma_encode(samples)
    frames = []
    for i in range(0, len(alaw), FRAME_SAMPLES):
        chunk = alaw[i : i + FRAME_SAMPLES]
        frames.append(chunk + bytes([SILENCE]) * (FRAME_SAMPLES - len(chunk)))
    return frames


def alaw_to_frames(data: bytes) -> list[bytes]:
    """Cut a prepared raw A-law byte stream into 160-byte frames."""
    return [
        data[i : i + FRAME_SAMPLES] + bytes([SILENCE]) * (FRAME_SAMPLES - len(data[i : i + FRAME_SAMPLES]))
        for i in range(0, len(data), FRAME_SAMPLES)
    ]


def load_frames(path: str) -> list[bytes]:
    """``.wav`` is converted; anything else is treated as raw 8 kHz A-law."""
    if path.lower().endswith(".wav"):
        return pcm_to_frames(wav_to_pcm8k(path))
    with open(path, "rb") as handle:
        return alaw_to_frames(handle.read())


def silence_frames(seconds: float) -> list[bytes]:
    return [bytes([SILENCE]) * FRAME_SAMPLES for _ in range(round(seconds / FRAME_SECONDS))]


async def play_frames(
    send: Callable[[bytes], bool],
    frames: Iterable[bytes],
    *,
    should_stop: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], "asyncio.Future[None] | object"] = asyncio.sleep,
    clock: Callable[[], float] | None = None,
) -> int:
    """Send frames at 20 ms pacing against a fixed schedule (no drift). Returns frames sent.

    Stops early when ``send`` returns False (call gone) or ``should_stop()`` is true.
    """
    now = clock or asyncio.get_running_loop().time
    start = now()
    sent = 0
    for index, frame in enumerate(_checked(frames)):
        if should_stop() or not send(frame):
            break
        sent += 1
        delay = start + (index + 1) * FRAME_SECONDS - now()
        if delay > 0:
            await sleep(delay)
    return sent


def _checked(frames: Iterable[bytes]) -> Iterator[bytes]:
    for frame in frames:
        if len(frame) != FRAME_SAMPLES:
            raise AudioError("every frame must be 160 bytes")
        yield frame
