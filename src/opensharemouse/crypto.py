"""Encryption for the link between machines.

Every machine is configured with the same password.  From it we derive a
pre-shared key (scrypt).  Each connection mixes fresh random nonces from both
sides into per-direction AES-256-GCM session keys (HKDF), so no two
connections ever reuse a key.  Frames carry a strictly increasing counter as
the GCM nonce, which also rejects replayed or reordered frames.

A wrong password simply makes the first encrypted frame fail to decrypt.
"""

from __future__ import annotations

import hashlib
import hmac
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

_PSK_SALT = b"opensharemouse/psk/v1"


class AuthError(Exception):
    """The peer's frames could not be authenticated (usually: wrong password)."""


def derive_psk(password: str) -> bytes:
    # cryptography's Scrypt rather than hashlib.scrypt: the Python that ships with
    # macOS is built against LibreSSL and has no hashlib.scrypt.
    return Scrypt(salt=_PSK_SALT, length=32, n=2**14, r=8, p=1).derive(password.encode("utf-8"))


def group_tag(psk: bytes) -> str:
    """A short public tag that tells machines sharing a password apart on the LAN
    without revealing anything about the password itself."""
    return hmac.new(psk, b"opensharemouse/group", hashlib.sha256).hexdigest()[:16]


def _hkdf(psk: bytes, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(psk)


class SessionCipher:
    """One direction of an encrypted link."""

    def __init__(self, key: bytes):
        self._aead = AESGCM(key)
        self._counter = 0

    def _nonce(self) -> bytes:
        n = struct.pack(">IQ", 0, self._counter)
        self._counter += 1
        return n

    def encrypt(self, plaintext: bytes) -> bytes:
        return self._aead.encrypt(self._nonce(), plaintext, None)

    def decrypt(self, ciphertext: bytes) -> bytes:
        try:
            return self._aead.decrypt(self._nonce(), ciphertext, None)
        except InvalidTag as e:
            raise AuthError("could not decrypt frame") from e


def session_ciphers(psk: bytes, nonce_initiator: bytes, nonce_responder: bytes,
                    is_initiator: bool) -> tuple[SessionCipher, SessionCipher]:
    """Return (sender, receiver) ciphers for this side of the connection."""
    salt = nonce_initiator + nonce_responder
    i2r = _hkdf(psk, salt, b"opensharemouse/v1 initiator->responder")
    r2i = _hkdf(psk, salt, b"opensharemouse/v1 responder->initiator")
    if is_initiator:
        return SessionCipher(i2r), SessionCipher(r2i)
    return SessionCipher(r2i), SessionCipher(i2r)
