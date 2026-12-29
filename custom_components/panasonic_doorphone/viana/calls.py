"""Builders and parsers for the call-related kick messages (monitor connect / disconnect)."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .kick import KickEnvelope
from .sdp import Sdp, SdpError, parse as parse_sdp


def _cdata(value: str) -> str:
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def build_kick(
    command: str,
    kick_id: int,
    base_viana_id: str,
    params: list[tuple[str, str]],
    kind: int = 1,
) -> str:
    """Serialize a request envelope. The kick id must be uppercase hex on the wire."""
    parts = [
        "<request>",
        f"<command>{command}</command>",
        f"<kickId>{kick_id & 0xFFFFFFFF:08X}</kickId>",
        f"<kind>{kind}</kind>",
        f"<device><id>{base_viana_id}</id></device>",
    ]
    for key, value in params:
        parts.append(f"<param><key>{key}</key><value>{_cdata(value)}</value></param>")
    parts.append("</request>")
    return "".join(parts)


def build_get_state(kick_id: int, base_viana_id: str, seq_no: int) -> str:
    payload = json.dumps(
        {"request": "getState", "seqNo": seq_no, "inHouse": True, "version": " 4.00", "capability": 255}
    )
    return build_kick("kickTerminal", kick_id, base_viana_id, [("JSON", payload)])


def build_monitor_connect(
    kick_id: int, base_viana_id: str, seq_no: int, door_no: int, sdp_offer: str, device_name: str = "door"
) -> str:
    payload = json.dumps(
        {
            "request": "connect",
            "attr": {
                "deviceInfo": {"deviceNo": door_no, "deviceName": device_name},
                "connectKind": 2,
                "isSlowSpeedVideoReception": False,
            },
            "seqNo": seq_no,
            "inHouse": True,
        }
    )
    return build_kick("kickTerminal", kick_id, base_viana_id, [("JSON", payload), ("SDP", sdp_offer)])


def build_disconnect(kick_id: int, base_viana_id: str, seq_no: int) -> str:
    payload = json.dumps(
        {
            "request": "disconnect",
            "attr": {"disconnectKind": 0, "reason": 0},
            "seqNo": seq_no,
            "inHouse": True,
        }
    )
    return build_kick("kickTerminal", kick_id, base_viana_id, [("JSON", payload)])


def build_connect_change(
    kick_id: int, base_viana_id: str, seq_no: int, door_no: int = 1, device_name: str = "door", connect_kind: int = 1
) -> str:
    """The request the official app sends after a monitor connect when the mic button is pressed
    (connectKind 1 = talk). Seen in a captured session, no SDP."""
    payload = json.dumps(
        {
            "request": "connectChange",
            "attr": {"deviceInfo": {"deviceNo": door_no, "deviceName": device_name}, "connectKind": connect_kind},
            "seqNo": seq_no,
            "inHouse": True,
        }
    )
    return build_kick("kickTerminal", kick_id, base_viana_id, [("JSON", payload)])


def build_status_ack(kick_id: int, base_viana_id: str) -> str:
    return build_kick("kick", kick_id, base_viana_id, [("status", "0")])


@dataclass
class ConnectResponse:
    seq_no: int | None
    accepted: bool
    reason: int
    sdp: Sdp | None


def parse_connect_response(envelope: KickEnvelope) -> ConnectResponse | None:
    """The base's answer to a connect request, or None if the envelope is something else."""
    payload = envelope.json
    if not payload or payload.get("response") != "connect":
        return None
    sdp_text = envelope.params.get("SDP")
    try:
        sdp = parse_sdp(sdp_text) if sdp_text else None
    except SdpError:
        sdp = None
    reason = payload.get("reason")
    seq_no = payload.get("seqNo")
    return ConnectResponse(
        seq_no=seq_no if isinstance(seq_no, int) else None,
        accepted=payload.get("result") is True,
        reason=reason if isinstance(reason, int) else -1,
        sdp=sdp,
    )
