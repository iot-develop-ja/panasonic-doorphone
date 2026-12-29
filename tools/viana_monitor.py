#!/usr/bin/env python3
"""Try the VIANA monitor flow against a real base unit, using a registration borrowed from the official app.

  --get-state   Read-only. Authenticate, send one getState kick to the base and print the shape of the answer.
  --connect N   Ask the base to start a monitor call for N seconds and save the decoded video and audio under
                ~/.doorphone-secrets/captures/. The intercom starts a call, so it needs
                --i-confirm-the-intercom-will-start-a-call. A disconnect is always sent at the end.

Secrets are never printed: the output has structure and counts only. The official app must be closed
(the same registration cannot be online twice) and the Home Assistant integration's own cloud connection
may drop while this runs, because it uses the same credentials.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import itertools
import json
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "panasonic_doorphone" / "viana"
SECRETS = Path("~/.doorphone-secrets").expanduser()
DEFAULT_APP_DIR = SECRETS / "c330" / "com.panasonic.psn.android.doorphoneconnect"
CONFIRM_FLAG = "--i-confirm-the-intercom-will-start-a-call"
SAFE_SCALARS = {"response", "request", "result", "reason", "seqNo", "resultCode", "inHouse"}


def load_viana():
    spec = importlib.util.spec_from_file_location(
        "viana_standalone", PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["viana_standalone"] = module
    spec.loader.exec_module(module)
    return module


def read_base_viana_id(app_dir: Path) -> str:
    """The base unit's VIANA id (kick destination) that the official app saved from the base's own answer."""
    db_dir = app_dir / "databases"
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("securitysettings.db", "securitysettings.db-wal", "securitysettings.db-shm"):
            if (db_dir / name).exists():
                shutil.copy(db_dir / name, tmp)
        conn = sqlite3.connect(str(Path(tmp) / "securitysettings.db"))
        try:
            row = conn.execute("select viana_id from baseinfo where viana_id is not null and viana_id != '' limit 1").fetchone()
        finally:
            conn.close()
    if not row:
        sys.exit("no base unit id found in the app data")
    return row[0]


def describe_value(value, depth: int = 0):
    """Key names and value types only; values are shown for a short allow-list of harmless keys."""
    if isinstance(value, dict):
        if depth >= 3:
            return "{...}"
        out = {}
        for key, item in value.items():
            out[key] = item if key in SAFE_SCALARS and isinstance(item, (bool, int, str)) and len(str(item)) < 40 else describe_value(item, depth + 1)
        return out
    if isinstance(value, list):
        return [f"list[{len(value)}]"] + ([describe_value(value[0], depth + 1)] if value and depth < 3 else [])
    return type(value).__name__


def describe_envelope(envelope) -> dict:
    return {
        "root": envelope.root,
        "command": envelope.command,
        "kind": envelope.kind,
        "result_code": envelope.result_code,
        "tags": envelope.tags,
        "param_keys": sorted(envelope.params),
        "json": describe_value(envelope.json) if envelope.json is not None else None,
    }


def local_ip_towards(base_ip: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((base_ip, 9))
        return sock.getsockname()[0]


async def open_channel(viana, session, args):
    signature = Path(args.signature_file).expanduser().read_text().strip()
    ctx = viana.build_ssl_context()
    channel = await viana.KickChannel.open(session, signature, ssl_context=ctx)
    auth = await channel.wait_for(lambda e: e.result_code is not None, 8)
    if auth is not None and auth.result_code != 0:
        await channel.close()
        raise SystemExit(f"authentication was refused (resultCode {auth.result_code})")
    print("authenticated" if auth is not None else "authentication sent (no explicit answer)")
    return channel


async def run_get_state(viana, args) -> int:
    base_id = read_base_viana_id(args.app_dir)
    kick_ids = itertools.count(int(time.time()) & 0xFFFFFFF0)
    async with aiohttp.ClientSession() as session:
        channel = await open_channel(viana, session, args)
        try:
            from_calls = importlib.import_module("viana_standalone.calls")
            seq_no = 1
            await channel.send(from_calls.build_get_state(next(kick_ids), base_id, seq_no))
            print("getState sent")
            answer = await channel.wait_for(
                lambda e: bool(e.json) and e.json.get("request") != "notifyState" and e.command != "auth", args.wait
            )
        finally:
            await channel.close()
    if answer is None:
        print("no answer within the wait time")
        return 1

    print(json.dumps(describe_envelope(answer), ensure_ascii=False, indent=1))
    return 0


def format_call_state(payload: dict | None) -> str | None:
    """One line per notice showing who is in which call; only device names and flags are kept."""
    calls = ((payload or {}).get("attr") or {}).get("callStateArray")
    if not isinstance(calls, list):
        return None

    def one(call) -> str:
        if not isinstance(call, dict) or not call.get("deviceName"):
            return "-"
        ringing = " ringing" if call.get("isRingSetting") is True else ""
        return f"{call['deviceName']}{call.get('deviceNo', '')}{ringing}"

    slots = []
    for entry in calls:
        if isinstance(entry, dict):
            subs = "".join(f"+{one(sub)}" for sub in entry.get("subCallArray") or [])
            slots.append(f"{entry.get('smartPNo')}:{one(entry.get('mainCall'))}{subs}")
    return " ".join(slots)


async def run_connect(viana, args) -> int:
    calls = importlib.import_module("viana_standalone.calls")
    capture_mod = importlib.import_module("viana_standalone.capture")
    ring_mod = importlib.import_module("viana_standalone.ring")
    base_id = read_base_viana_id(args.app_dir)
    local_ip = args.local_ip or local_ip_towards(args.base_ip)
    kick_ids = itertools.count(int(time.time()) & 0xFFFFFFF0)
    seq_nos = itertools.count(1)
    if args.attr:
        extra = json.loads(args.attr)
        original = calls.build_monitor_connect

        def patched(kick_id, base_id_, seq_no, door_no, offer, device_name="door"):
            text = original(kick_id, base_id_, seq_no, door_no, offer, device_name)
            start = text.index('{"request": "connect"')
            payload_end = text.index('"inHouse": true}', start) + len('"inHouse": true}')
            body = json.loads(text[start:payload_end])
            body["attr"].update(extra)
            return text[:start] + json.dumps(body) + text[payload_end:]

        calls.build_monitor_connect = patched
        import viana_standalone.monitor as monitor_mod

        monitor_mod.calls.build_monitor_connect = patched
    registrar = None
    if args.sip_terminal:
        sip_mod = importlib.import_module("viana_standalone.sip")
        registrar = sip_mod.SipRegistrar(args.base_ip, args.sip_terminal, args.sip_mac_file.read_text().strip(), local_ip)
        await registrar.start()
        try:
            await asyncio.wait_for(registrar.registered.wait(), 6)
            print("SIP registered as the terminal")
        except asyncio.TimeoutError:
            print("SIP registration got no 200 OK within 6 s")
        await asyncio.sleep(1)
    capture = capture_mod.Capture(args.out_dir, datetime.now().strftime("%Y%m%d-%H%M%S"))
    sent_connect = False
    async with aiohttp.ClientSession() as session:
        channel = await open_channel(viana, session, args)

        def on_envelope(envelope) -> None:
            if envelope.json is not None:
                print("inbound:", json.dumps(describe_value(envelope.json), ensure_ascii=False))
                state = format_call_state(envelope.json)
                if state is not None:
                    print("calls:", state)
                door = (envelope.json.get("attr") or {}).get("doorState")
                if door:
                    print("doorState:", json.dumps(door, ensure_ascii=False))
            session_obj.handle_kick(envelope)
            # acknowledging a ring notice cuts the ring short, so leave those unanswered
            if envelope.root == "request" and envelope.kick_id is not None and not ring_mod.is_door_ring(envelope):
                asyncio.get_running_loop().create_task(channel.send(calls.build_status_ack(envelope.kick_id, base_id)))

        async def send_kick(text: str) -> None:
            nonlocal sent_connect
            if '"request": "connect"' in text:
                sent_connect = True
            await channel.send(text)

        session_obj = viana.MonitorSession(
            send_kick, base_id, local_ip, capture.on_nal, capture.on_audio, door_no=args.door_no, device_name=args.device_name, kick_ids=kick_ids, seq_nos=seq_nos
        )
        channel.add_handler(on_envelope)
        code = 0
        try:
            print(f"starting the monitor call for {args.connect:.0f}s (local address {local_ip})")
            await session_obj.start()
            print("the base accepted the call; receiving")
            if args.send_audio:
                audio_mod = importlib.import_module("viana_standalone.audio")
                frames = audio_mod.load_frames(str(args.send_audio))
                if args.talk:
                    await session_obj.start_talk()
                    print("sent connectChange (talk)")
                # the official app streams from the start of the call (silence while the mic is idle)
                frames = audio_mod.silence_frames(args.audio_delay) + frames
                sent = await audio_mod.play_frames(session_obj.send_audio, frames)
                print(f"sent {sent} of {len(frames)} audio frames (20 ms each)")
                await asyncio.sleep(max(0.0, args.connect - args.audio_delay - sent * audio_mod.FRAME_SECONDS))
            else:
                await asyncio.sleep(args.connect)
        except viana.MonitorError as err:
            print(f"monitor failed: {err}")
            code = 1
        finally:
            try:
                if session_obj.active:
                    await session_obj.stop()
                elif sent_connect:
                    await channel.send(calls.build_disconnect(next(kick_ids), base_id, next(seq_nos)))
            except Exception as err:
                print(f"disconnect could not be sent: {type(err).__name__}")
            await asyncio.sleep(1)
            for label, rx in (("video", session_obj.video), ("audio", session_obj.audio)):
                if rx is not None:
                    top = sorted(rx.sizes.items(), key=lambda kv: -kv[1])[:5]
                    print(f"{label} raw datagrams {rx.raw_datagrams}, foreign {rx.foreign_datagrams}, sources {sorted(rx.sources)}, top sizes {top}, udp errors {rx.errors[:3]}")
            sdp_obj = getattr(session_obj, "last_sdp", None)
            if sdp_obj is not None:
                print("base sdp:", [(m.kind, m.port, m.payload_type, m.pairing_id is not None, m.xor_data is not None) for m in sdp_obj.media], sdp_obj.connection_ip)
            if session_obj.video is not None:
                print(f"video packets {session_obj.video.media_packets}, challenges answered {session_obj.video.challenges}")
            if session_obj.audio is not None:
                print(f"audio packets {session_obj.audio.media_packets}, challenges answered {session_obj.audio.challenges}")
            capture.close()
            await channel.close()
            if registrar is not None:
                print(f"SIP notifies answered {registrar.notifies}")
                registrar.stop()

    print(json.dumps(capture.summary(), indent=1))
    return code


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--get-state", action="store_true")
    mode.add_argument("--connect", type=float, metavar="SECONDS")
    parser.add_argument(CONFIRM_FLAG, dest="confirmed", action="store_true")
    parser.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR)
    parser.add_argument("--signature-file", default=str(SECRETS / "viana_signature.txt"))
    parser.add_argument("--out-dir", type=Path, default=SECRETS / "captures")
    parser.add_argument("--base-ip", help="base unit LAN address, used to pick the local address for the media sockets")
    parser.add_argument("--local-ip")
    parser.add_argument("--sip-terminal", help="register this terminal number (e.g. 23) over SIP before the call; needs --sip-mac-file")
    parser.add_argument("--sip-mac-file", type=Path, default=SECRETS / "sip_mac.txt")
    parser.add_argument("--attr", help='JSON merged into the connect "attr" (experiments), e.g. {"isSlowSpeedVideoReception": true}')
    parser.add_argument("--device-name", default="door", help="door (door unit) or nwcam (sensor camera)")
    parser.add_argument("--door-no", type=int, default=1)
    parser.add_argument("--send-audio", type=Path, help="WAV (16-bit PCM) or raw 8 kHz A-law file to play to the door unit during --connect")
    parser.add_argument("--talk", action="store_true", help="send connectChange (connectKind 1, the official app's mic button) before the audio")
    parser.add_argument("--audio-delay", type=float, default=2.0, help="seconds to wait after the call starts before sending audio")
    parser.add_argument("--wait", type=float, default=12.0)
    args = parser.parse_args(argv)
    if args.connect is not None:
        if not args.confirmed:
            parser.error(f"--connect makes the intercom start a call; add {CONFIRM_FLAG} to proceed")
        if not (args.base_ip or args.local_ip):
            parser.error("--connect needs --base-ip (or --local-ip)")
        if not 1 <= args.connect <= 120:
            parser.error("--connect takes 1 to 120 seconds")
    return args


async def main(argv=None) -> int:
    args = parse_args(argv)
    viana = load_viana()
    return await (run_get_state(viana, args) if args.get_state else run_connect(viana, args))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
