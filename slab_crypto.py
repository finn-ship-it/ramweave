"""Borrower-side authenticated encryption using the installed macOS crypto API.

Wire envelope: b"RWE1" || 16-byte IV || AES-256-CBC-PKCS7 ciphertext ||
32-byte HMAC-SHA256. The MAC authenticates a domain separator, the length and
contents of the associated data, and every preceding envelope byte. The MAC is
verified before CBC decryption. AAD must bind the allocation, slab, version and
plaintext length; the borrower must retain the expected version itself.

This prototype uses encrypt-then-MAC with two independently random 256-bit keys.
It does not implement AES in Python or invoke an external encryption process.
CPython does not guarantee erasure of keys or temporary plaintext copies.
"""

import ctypes
import hmac
import os
import struct
import sys


class CryptoError(ValueError):
    """An envelope could not be authenticated or decoded."""


MAGIC = b"RWE1"
KEY_BYTES = 64
IV_BYTES = 16
TAG_BYTES = 32
MAX_OVERHEAD = len(MAGIC) + IV_BYTES + 16 + TAG_BYTES
BACKEND = "macOS CommonCrypto AES-256-CBC + HMAC-SHA256"
_DOMAIN = b"RamWeave slab encrypt-then-MAC v1\x00"

if sys.platform != "darwin":
    raise RuntimeError("This prototype requires macOS CommonCrypto; see README.md")

# The operating system's existing cryptographic runtime, not project data.
_commoncrypto = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")
_cccrypt = _commoncrypto.CCCrypt
_cccrypt.argtypes = [
    ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
    ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
    ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
]
_cccrypt.restype = ctypes.c_int


def new_key():
    """Return independently random encryption and authentication key material."""
    return os.urandom(KEY_BYTES)


def _bytes(value, name):
    if not isinstance(value, bytes):
        raise TypeError(name + " must be bytes")


def _validate(key, aad):
    _bytes(key, "key")
    _bytes(aad, "aad")
    if len(key) != KEY_BYTES:
        raise ValueError("key must contain 64 random bytes")


def _aes_cbc(operation, key, iv, data, padding=True):
    """Call native AES; padding=False is used only by the known-answer test."""
    out_size = len(data) + 16
    out = ctypes.create_string_buffer(out_size)
    moved = ctypes.c_size_t()
    # kCCEncrypt=0, kCCDecrypt=1, kCCAlgorithmAES=0, kCCOptionPKCS7Padding=1.
    status = _cccrypt(operation, 0, int(padding), key, len(key), iv,
                      data, len(data), out, out_size, ctypes.byref(moved))
    try:
        if status != 0:
            raise CryptoError("slab authentication or decoding failed")
        return ctypes.string_at(out, moved.value)
    finally:
        ctypes.memset(out, 0, out_size)


def _tag(mac_key, aad, envelope_without_tag):
    digest = hmac.new(mac_key, digestmod="sha256")
    digest.update(_DOMAIN)
    digest.update(struct.pack("!Q", len(aad)))
    digest.update(aad)
    digest.update(envelope_without_tag)
    return digest.digest()


def encrypt(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """Encrypt one slab, authenticating caller-supplied canonical metadata."""
    _validate(key, aad)
    _bytes(plaintext, "plaintext")
    iv = os.urandom(IV_BYTES)
    ciphertext = _aes_cbc(0, key[:32], iv, plaintext)
    prefix = MAGIC + iv + ciphertext
    return prefix + _tag(key[32:], aad, prefix)


def decrypt(key: bytes, envelope: bytes, aad: bytes) -> bytes:
    """Authenticate metadata and ciphertext before releasing any plaintext."""
    _validate(key, aad)
    _bytes(envelope, "envelope")
    if (len(envelope) < len(MAGIC) + IV_BYTES + 16 + TAG_BYTES
            or envelope[:len(MAGIC)] != MAGIC
            or (len(envelope) - len(MAGIC) - IV_BYTES - TAG_BYTES) % 16):
        raise CryptoError("slab authentication or decoding failed")
    prefix, tag = envelope[:-TAG_BYTES], envelope[-TAG_BYTES:]
    expected = _tag(key[32:], aad, prefix)
    if not hmac.compare_digest(tag, expected):
        raise CryptoError("slab authentication or decoding failed")
    return _aes_cbc(1, key[:32], prefix[len(MAGIC):len(MAGIC) + IV_BYTES],
                    prefix[len(MAGIC) + IV_BYTES:])
