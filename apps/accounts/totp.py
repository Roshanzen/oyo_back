import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def generate_totp_secret(length: int = 20) -> str:
    """Generate a Base32-encoded random TOTP secret using stdlib secrets."""
    raw = secrets.token_bytes(length)
    return base64.b32encode(raw).decode('ascii').rstrip('=')


def _totp_at(secret: str, counter: int, digits: int = 6) -> str:
    padded = secret.strip().upper()
    rem = len(padded) % 8
    if rem:
        padded += '=' * (8 - rem)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack('>Q', counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def verify_totp_code(secret: str, code: str, window: int = 1, interval: int = 30) -> bool:
    """Verify a 6-digit RFC 6238 TOTP code within +/- window intervals."""
    if not secret or not code:
        return False
    clean_code = ''.join(ch for ch in str(code).strip() if ch.isdigit())
    if len(clean_code) != 6:
        return False
    try:
        current_counter = int(time.time() // interval)
        for delta in range(-window, window + 1):
            expected = _totp_at(secret, current_counter + delta)
            if hmac.compare_digest(expected, clean_code):
                return True
    except Exception:
        return False
    return False


def build_otpauth_uri(email: str, secret: str, issuer: str = 'OyoPasal') -> str:
    label = quote(f"{issuer}:{email}")
    iss = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret}&issuer={iss}&digits=6&period=30"
