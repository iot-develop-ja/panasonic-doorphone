import hashlib

from custom_components.panasonic_doorphone.viana import sip


def test_password_is_upper_md5_of_lowercase_mac():
    assert sip.password_for("AABBCCDDEEFF") == hashlib.md5(b"aabbccddeeff").hexdigest().upper()


def test_parse_challenge_reads_digest_fields():
    text = 'SIP/2.0 401 Unauthorized\r\nWWW-Authenticate: Digest realm="PSNPhoneSystem", nonce="abc123", algorithm=MD5, qop="auth"\r\n\r\n'
    challenge = sip.parse_challenge(text)
    assert challenge["realm"] == "PSNPhoneSystem" and challenge["nonce"] == "abc123" and challenge["qop"] == "auth"


def test_parse_challenge_without_header():
    assert sip.parse_challenge("SIP/2.0 200 OK\r\n\r\n") is None


def test_authorization_matches_digest_formula():
    registrar = sip.SipRegistrar("192.0.2.1", "23", "aabbccddeeff", "192.0.2.2")
    registrar._challenge = {"realm": "PSNPhoneSystem", "nonce": "n0nce"}
    header = registrar._authorization("sip:192.0.2.1;transport=udp")
    fields = dict(part.strip().split("=", 1) for part in header.removeprefix("Digest ").split(", "))
    ha1 = hashlib.md5(f"23:PSNPhoneSystem:{sip.password_for('aabbccddeeff')}".encode()).hexdigest()
    ha2 = hashlib.md5(b"REGISTER:sip:192.0.2.1;transport=udp").hexdigest()
    expected = hashlib.md5(f"{ha1}:n0nce:00000001:{fields['cnonce'].strip(chr(34))}:auth:{ha2}".encode()).hexdigest()
    assert fields["response"].strip('"') == expected
