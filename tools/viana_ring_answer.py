#!/usr/bin/env python3
"""Experiment: wait for the doorbell, answer it and play a short sound at the door unit.

The answer is a "connect" with connectKind 1 (talk) to the door unit, which is what the official app
sends when its answer button is pressed; voice RTP then carries the same mark as usual. Close the official app and disable the Home Assistant integration first.

With --observe SECONDS it does not answer. It only prints how the call state changes after the ring,
to learn what is notified when another device answers.

  python tools/viana_ring_answer.py --base-ip 192.168.10.102 --sip-terminal 23 \
    --i-confirm-the-intercom-will-start-a-call
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import math
import struct
import sys
import tempfile
import wave
from datetime import datetime
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
import viana_monitor as common  # noqa: E402


def write_tone(path: Path, volume: float, seconds: float = 4.0) -> None:
    """Two alternating tones (660/880 Hz, 0.25 s each) at the given fraction of full scale."""
    rate = 8000
    samples = (
        int(32767 * volume * math.sin(2 * math.pi * (660 if (i // 2000) % 2 == 0 else 880) * i / rate))
        for i in range(int(rate * seconds))
    )
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<h", s) for s in samples))


async def wait_for_ring(viana, args) -> bool:
    ring = importlib.import_module("viana_standalone.ring")
    rang = asyncio.Event()
    async with aiohttp.ClientSession() as session:
        channel = await common.open_channel(viana, session, args)

        def on_envelope(envelope) -> None:
            state = common.format_call_state(envelope.json)
            if state is not None:
                print(f"{datetime.now():%H:%M:%S} calls: {state}")
            if ring.is_door_ring(envelope):
                rang.set()

        channel.add_handler(on_envelope)
        print(f"waiting up to {args.wait:.0f}s for the doorbell")
        try:
            await asyncio.wait_for(rang.wait(), args.wait)
            print(f"{datetime.now():%H:%M:%S} doorbell")
            if args.observe:
                await asyncio.sleep(args.observe)
            return True
        except asyncio.TimeoutError:
            print("no doorbell within the wait time")
            return False
        finally:
            await channel.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-ip", required=True)
    parser.add_argument("--sip-terminal", required=True)
    parser.add_argument(common.CONFIRM_FLAG, dest="confirmed", action="store_true")
    parser.add_argument("--observe", type=float, default=0.0, help="do not answer; print the call state for this long")
    parser.add_argument("--volume", type=float, default=0.1, help="tone level, fraction of full scale")
    parser.add_argument("--wait", type=float, default=300.0)
    opts = parser.parse_args()
    if not (opts.confirmed or opts.observe > 0):
        parser.error(f"answering needs {common.CONFIRM_FLAG}")
    if not 0 < opts.volume <= 1:
        parser.error("--volume takes a value above 0 and up to 1")

    with tempfile.TemporaryDirectory() as tmp:
        tone = Path(tmp) / "tone.wav"
        write_tone(tone, opts.volume)
        args = common.parse_args([
            "--connect", "15", common.CONFIRM_FLAG, "--send-audio", str(tone),
            # answering a ring is a connect with connectKind 1 (talk), as the official app does
            "--attr", '{"connectKind": 1}',
            "--base-ip", opts.base_ip, "--sip-terminal", opts.sip_terminal,
        ])
        args.wait, args.observe = opts.wait, opts.observe
        viana = common.load_viana()
        if not await wait_for_ring(viana, args):
            return 1
        if args.observe:
            return 0
        code = await common.run_connect(viana, args)
        print(f"{datetime.now():%H:%M:%S} finished")
        return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
