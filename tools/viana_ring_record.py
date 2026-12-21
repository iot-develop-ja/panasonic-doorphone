#!/usr/bin/env python3
"""Wait for the doorbell and record the video the base pushes to this handset.

Uses the registration borrowed from the official app, so the app must be closed and the Home Assistant
integration's cloud connection should be off while this runs. It listens, takes the ring's video
offer, receives the video over UDP and writes a clip and a still under ~/.doorphone-secrets/captures/.
Nothing is sent to the base except the SIP registration and the RTP keepalive.

  python tools/viana_ring_record.py --base-ip 192.168.10.102 --sip-terminal 23 --wait 120
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
from datetime import datetime
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
import viana_monitor as common  # noqa: E402


async def run(args) -> int:
    viana = common.load_viana()
    calls = importlib.import_module("viana_standalone.calls")
    clips = importlib.import_module("viana_standalone.clips")
    ring = importlib.import_module("viana_standalone.ring")
    base_id = common.read_base_viana_id(args.app_dir)
    local_ip = args.local_ip or common.local_ip_towards(args.base_ip)
    done = asyncio.Event()
    result: dict = {}

    def on_done(nals: list[bytes]) -> None:
        stem = datetime.now().strftime("%Y%m%d-%H%M%S")
        mp4, jpeg = clips.save_clip(nals, args.out_dir, f"ring-{stem}", args.keep)
        result.update(nals=len(nals), mp4=str(mp4) if mp4 else None, jpeg=jpeg is not None)
        done.set()

    recorder = ring.RingRecorder(on_done, accept=ring.is_door_ring if args.door_only else (lambda envelope: True))
    registrar = None
    if args.sip_terminal:
        sip_mod = importlib.import_module("viana_standalone.sip")
        registrar = sip_mod.SipRegistrar(args.base_ip, args.sip_terminal, args.sip_mac_file.read_text().strip(), local_ip)
        await registrar.start()
        await asyncio.wait_for(registrar.registered.wait(), 6)
        print("SIP registered as the terminal")
    async with aiohttp.ClientSession() as session:
        channel = await common.open_channel(viana, session, args)

        def on_envelope(envelope) -> None:
            shape = {"root": envelope.root, "command": envelope.command, "params": sorted(envelope.params)}
            if envelope.json:
                shape["json_request"] = envelope.json.get("request") or envelope.json.get("response")
            if envelope.json and envelope.json.get("request") == "notifyState":
                calls_ = (envelope.json.get("attr") or {}).get("callStateArray")
                if isinstance(calls_, list):
                    shape["call_state"] = [c.get("mainCall") for c in calls_ if isinstance(c, dict)][:3]
            print(f"{datetime.now():%H:%M:%S} inbound:", json.dumps(shape))
            if recorder.handle_kick(envelope):
                print("video offer received; recording")
                if args.ack and envelope.kick_id is not None:
                    asyncio.get_running_loop().create_task(channel.send(calls.build_status_ack(envelope.kick_id, base_id)))

        channel.add_handler(on_envelope)
        print(f"waiting up to {args.wait:.0f}s for the doorbell")

        async def progress() -> None:
            last = -1
            while True:
                await asyncio.sleep(1)
                if recorder.video is not None and recorder.video.media_packets != last:
                    last = recorder.video.media_packets
                    print(f"{datetime.now():%H:%M:%S} video packets {last}")

        progress_task = asyncio.get_running_loop().create_task(progress())
        try:
            await asyncio.wait_for(done.wait(), args.wait)
        except asyncio.TimeoutError:
            print("no ring video within the wait time")
        progress_task.cancel()
        await recorder.stop()
        if recorder.video is not None:
            print(f"video packets {recorder.video.media_packets}, challenges answered {recorder.video.challenges}, raw datagrams {recorder.video.raw_datagrams}")
        await channel.close()
    if registrar is not None:
        registrar.stop()
    print(json.dumps(result))
    return 0 if result else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-ip", required=True)
    parser.add_argument("--local-ip")
    parser.add_argument("--sip-terminal")
    parser.add_argument("--sip-mac-file", type=Path, default=common.SECRETS / "sip_mac.txt")
    parser.add_argument("--app-dir", type=Path, default=common.DEFAULT_APP_DIR)
    parser.add_argument("--signature-file", default=str(common.SECRETS / "viana_signature.txt"))
    parser.add_argument("--out-dir", type=Path, default=common.SECRETS / "captures")
    parser.add_argument("--ack", action="store_true", help="send a status kick back for the offer (it may end the ring early)")
    parser.add_argument("--door-only", action="store_true", help="skip the sensor camera motion events")
    parser.add_argument("--keep", type=int, default=5)
    parser.add_argument("--wait", type=float, default=120.0)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
