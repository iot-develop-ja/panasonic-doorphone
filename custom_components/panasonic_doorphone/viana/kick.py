"""The VIANA kick XML envelope exchanged on the persistent WebSocket."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any


class KickError(Exception):
    pass


@dataclass
class KickEnvelope:
    root: str
    command: str
    kick_id: int | None = None
    kind: int | None = None
    devices: list[str] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)
    result_code: int | None = None
    tags: list[str] = field(default_factory=list)

    @property
    def json(self) -> dict[str, Any] | None:
        value = self.params.get("JSON")
        if value is None:
            return None
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None


def build_auth(signature_device_id: str) -> str:
    return (
        "<request>\n<command>auth</command>\n"
        f"<authentication>Basic {signature_device_id}</authentication>\n</request>"
    )


def parse(text: str) -> KickEnvelope:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as err:
        raise KickError("invalid XML") from err
    if root.tag not in ("request", "notice", "response"):
        raise KickError(f"unexpected root <{root.tag}>")
    kick_id = None
    raw_id = (root.findtext("kickId") or "").strip()
    if raw_id:
        try:
            kick_id = int(raw_id, 16)
        except ValueError:
            kick_id = None
    kind = None
    raw_kind = (root.findtext("kind") or "").strip()
    if raw_kind.lstrip("-").isdigit():
        kind = int(raw_kind)
    params: dict[str, str] = {}
    for param in root.findall("param"):
        key = (param.findtext("key") or "").strip()
        if key:
            params[key] = param.findtext("value") or ""
    result_code = None
    raw_result = (root.findtext("resultCode") or "").strip()
    if raw_result.lstrip("-").isdigit():
        result_code = int(raw_result)
    return KickEnvelope(
        root=root.tag,
        result_code=result_code,
        tags=[child.tag for child in root],
        command=(root.findtext("command") or "").strip(),
        kick_id=kick_id,
        kind=kind,
        devices=[(d.findtext("id") or "").strip() for d in root.findall("device")],
        params=params,
    )


def detect_ring(envelope: KickEnvelope) -> bool | None:
    """True while a call is ringing, False when a call-state update has no ringing call.

    None when the envelope is not a call-state notification.
    """
    payload = envelope.json
    if not payload or payload.get("request") != "notifyState":
        return None
    calls = (payload.get("attr") or {}).get("callStateArray")
    if not isinstance(calls, list):
        return None
    for call in calls:
        main = call.get("mainCall") if isinstance(call, dict) else None
        if isinstance(main, dict) and main.get("deviceName") == "door" and main.get("isRingSetting") is True:
            return True
    return False


def active_calls(envelope: KickEnvelope) -> set[tuple[str, int]] | None:
    """Devices with a motion event, as (name, number).

    The door unit ringing is a doorbell, not motion. Every other device reports motion with
    isRingSetting false (sensor camera) or true (wireless camera).

    None when the envelope is not a call-state notification.
    """
    payload = envelope.json
    if not payload or payload.get("request") != "notifyState":
        return None
    calls = (payload.get("attr") or {}).get("callStateArray")
    if not isinstance(calls, list):
        return None
    found: set[tuple[str, int]] = set()
    for call in calls:
        main = call.get("mainCall") if isinstance(call, dict) else None
        if not isinstance(main, dict):
            continue
        name, number, ring = main.get("deviceName"), main.get("deviceNo"), main.get("isRingSetting")
        if isinstance(name, str) and isinstance(number, int) and (ring is False or (ring is True and name == "wcam")):
            found.add((name, number))
    return found
