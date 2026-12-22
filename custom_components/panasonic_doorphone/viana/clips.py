"""Save a ringing call's H.264 stream as an MP4 clip and a JPEG still."""
from __future__ import annotations

import io
import os
from fractions import Fraction
from pathlib import Path

import av

FRAME_RATE = 15


def write_mp4(nals: list[bytes], path: Path) -> bool:
    """Remux the Annex B stream into MP4 without re-encoding."""
    try:
        source = av.open(io.BytesIO(b"".join(nals)), format="h264", options={"framerate": str(FRAME_RATE)})
    except av.error.FFmpegError:
        return False
    try:
        stream = source.streams.video[0]
        target = av.open(str(path), "w", format="mp4")
        try:
            out = target.add_stream_from_template(stream)
            written = 0
            for packet in source.demux(stream):
                if packet.size == 0:
                    continue
                packet.time_base = Fraction(1, FRAME_RATE)
                packet.pts = packet.dts = written
                packet.duration = 1
                packet.stream = out
                target.mux(packet)
                written += 1
        finally:
            target.close()
    except av.error.FFmpegError:
        return False
    finally:
        source.close()
    return written > 0


def first_frame_jpeg(nals: list[bytes], top_left_quarter: bool = False) -> bytes | None:
    codec = av.CodecContext.create("h264", "r")
    frame = None
    try:
        packets = [*codec.parse(b"".join(nals)), *codec.parse(None)]
    except av.error.FFmpegError:
        return None
    for packet in packets:
        try:
            frames = codec.decode(packet)
        except av.error.FFmpegError:
            continue
        if frames:
            frame = frames[0]
            break
    if frame is None:
        return None
    if top_left_quarter:
        pixels = frame.to_ndarray(format="rgb24")[: frame.height // 2, : frame.width // 2]
        frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width, encoder.height = frame.width, frame.height
    encoder.pix_fmt = "yuvj420p"
    encoder.time_base = Fraction(1, 25)
    out = encoder.encode(frame.reformat(format="yuvj420p")) + encoder.encode(None)
    return b"".join(bytes(p) for p in out) or None


def save_clip(nals: list[bytes], directory: Path, stem: str, keep: int) -> tuple[Path | None, bytes | None]:
    """Write ``stem.mp4`` and ``stem.jpg`` and keep only the newest ``keep`` clips."""
    directory.mkdir(parents=True, exist_ok=True)
    jpeg = first_frame_jpeg(nals)
    if jpeg is not None:
        (directory / f"{stem}.jpg").write_bytes(jpeg)
    mp4 = directory / f"{stem}.mp4"
    saved = write_mp4(nals, mp4)
    prune(directory, keep)
    return (mp4 if saved else None), jpeg


def prune(directory: Path, keep: int) -> None:
    stems = sorted({p.stem for p in directory.iterdir() if p.suffix in (".mp4", ".jpg")}, reverse=True)
    for stem in stems[keep:]:
        for suffix in (".mp4", ".jpg"):
            try:
                os.remove(directory / f"{stem}{suffix}")
            except FileNotFoundError:
                pass
