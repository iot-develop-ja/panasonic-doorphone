"""Derive the VIANA signatureDeviceId from an on-disk kiki.dat.

kiki.dat is the bytewise NOT of the printable Base64 form of an AES-256-CBC
ciphertext. The first 0x119 bytes of the plaintext are `<24 hex>:<256 hex>`;
their Base64 is the value used as HTTP Basic credentials for the VIANA ELB and
the kick WebSocket.

The AES key is not shipped here. The caller supplies it, for example by reading
it from the user's own copy of the official app's native library.
"""
from __future__ import annotations

import base64
import re

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

RECORD_LEN = 0x119
AES_IV = bytes([0x55]) * 16
_RECORD = re.compile(rb"[0-9A-Fa-f]{24}:[0-9A-Fa-f]{256}")


class IdentityError(Exception):
    pass


def decode_kiki(raw: bytes, aes_key: bytes) -> str:
    if len(aes_key) != 32:
        raise IdentityError("AES key must be 32 bytes")
    wire = bytes(b ^ 0xFF for b in raw)
    try:
        ciphertext = base64.b64decode(b"".join(wire.split()), validate=True)
    except ValueError as err:
        raise IdentityError("kiki.dat is not valid") from err
    if not ciphertext or len(ciphertext) % 16:
        raise IdentityError("kiki.dat has an unexpected length")
    plaintext = Cipher(algorithms.AES(aes_key), modes.CBC(AES_IV)).decryptor().update(ciphertext)
    record = plaintext[:RECORD_LEN]
    if not _RECORD.fullmatch(record):
        raise IdentityError("kiki.dat did not decrypt to the expected record (wrong key?)")
    return base64.b64encode(record).decode()


def is_valid_signature(value: str) -> bool:
    """Check the shape of a signatureDeviceId without revealing any part of it."""
    try:
        record = base64.b64decode(value.strip().encode(), validate=True)
    except ValueError:
        return False
    return len(record) == RECORD_LEN and _RECORD.fullmatch(record) is not None
