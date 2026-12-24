"""Verify minisign signatures (Ed25519, prehashed BLAKE2b-512) with `cryptography`.

Format reference: https://jedisct1.github.io/minisign/

Public key: one base64 line of `"Ed" || key_id (8 bytes) || public_key (32 bytes)`, optionally
preceded by an `untrusted comment:` line.

Signature file, four lines:

    untrusted comment: <text>
    base64("ED" || key_id (8) || ed25519(BLAKE2b-512(message)) (64))
    trusted comment: <text>
    base64(ed25519(signature (64) || trusted_comment_bytes))

Only the prehashed `ED` algorithm is accepted. The legacy `Ed` form (signing the raw message) is
refused, as the spec recommends for new verifiers. Both the file signature and the global signature
over the trusted comment must verify. The module imports only the standard library and
`cryptography`, so the release tooling can load it by file path to verify with exactly the code the
app runs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

__all__ = [
    "MAX_SIGNATURE_BYTES",
    "MinisignError",
    "PublicKey",
    "Signature",
    "parse_public_key",
    "parse_signature",
    "verify",
]

PUBLIC_KEY_ALG: Final = b"Ed"
PREHASHED_SIG_ALG: Final = b"ED"
LEGACY_SIG_ALG: Final = b"Ed"
UNTRUSTED_PREFIX: Final = "untrusted comment: "
TRUSTED_PREFIX: Final = "trusted comment: "
# A real signature file is about 300 bytes; anything far past that is not a minisign signature.
MAX_SIGNATURE_BYTES: Final = 4096


class MinisignError(Exception):
    """A key or signature is malformed, or a signature does not verify."""


@dataclass(frozen=True, slots=True)
class PublicKey:
    key_id: bytes
    raw: bytes

    @property
    def key_id_hex(self) -> str:
        # minisign prints key ids as the little-endian 64-bit integer in upper-case hex.
        return self.key_id[::-1].hex().upper()


@dataclass(frozen=True, slots=True)
class Signature:
    algorithm: bytes
    key_id: bytes
    signature: bytes
    trusted_comment: str
    global_signature: bytes


def _b64(value: str) -> bytes:
    try:
        return base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MinisignError("not valid base64") from exc


def parse_public_key(text: str) -> PublicKey:
    """Parse a minisign public key from its base64 line or a full `.pub` file."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        raise MinisignError("empty public key")
    if lines[0].startswith(UNTRUSTED_PREFIX):
        lines = lines[1:]
    if len(lines) != 1:
        raise MinisignError("public key must be one base64 line")
    data = _b64(lines[0])
    if len(data) != 42 or data[:2] != PUBLIC_KEY_ALG:
        raise MinisignError("not an Ed25519 minisign public key")
    return PublicKey(key_id=data[2:10], raw=data[10:42])


def parse_signature(text: str) -> Signature:
    """Parse a `.minisig` file. Raises `MinisignError` on any structural problem."""
    if len(text.encode("utf-8", errors="replace")) > MAX_SIGNATURE_BYTES:
        raise MinisignError("signature file too large")
    lines = text.splitlines()
    # A trailing newline is normal; anything else past the fourth line is not.
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) != 4:
        raise MinisignError("signature file must have four lines")
    untrusted, sig_line, trusted_line, global_line = lines
    if not untrusted.startswith(UNTRUSTED_PREFIX):
        raise MinisignError("missing untrusted comment")
    if not trusted_line.startswith(TRUSTED_PREFIX):
        raise MinisignError("missing trusted comment")
    sig = _b64(sig_line)
    if len(sig) != 74:
        raise MinisignError("bad signature length")
    algorithm = sig[:2]
    if algorithm == LEGACY_SIG_ALG:
        raise MinisignError("legacy (non-prehashed) signatures are not accepted")
    if algorithm != PREHASHED_SIG_ALG:
        raise MinisignError("unsupported signature algorithm")
    global_sig = _b64(global_line)
    if len(global_sig) != 64:
        raise MinisignError("bad trusted comment signature length")
    return Signature(
        algorithm=algorithm,
        key_id=sig[2:10],
        signature=sig[10:74],
        trusted_comment=trusted_line[len(TRUSTED_PREFIX) :],
        global_signature=global_sig,
    )


def verify(message: bytes, signature_text: str, keys: Iterable[PublicKey]) -> Signature:
    """Verify `message` against a minisign signature made by one of `keys`.

    Returns the parsed signature (so the caller can read the trusted comment) or raises
    `MinisignError`. The key is chosen by key id; a signature by any other key fails.
    """
    sig = parse_signature(signature_text)
    key = next((k for k in keys if k.key_id == sig.key_id), None)
    if key is None:
        raise MinisignError("signed by an unknown key")
    public = Ed25519PublicKey.from_public_bytes(key.raw)
    digest = hashlib.blake2b(message, digest_size=64).digest()
    try:
        public.verify(sig.signature, digest)
    except InvalidSignature as exc:
        raise MinisignError("signature does not match") from exc
    try:
        public.verify(sig.global_signature, sig.signature + sig.trusted_comment.encode("utf-8"))
    except InvalidSignature as exc:
        raise MinisignError("trusted comment signature does not match") from exc
    return sig
