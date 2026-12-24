"""The app's minisign verifier: prehashed Ed25519 signatures with a trusted comment."""

from __future__ import annotations

import base64

import pytest

from searchmob_desktop import minisign
from tests.update.support import new_key, signing_tool

MESSAGE = b'{"tag": "v26.12.01"}\n'


def test_valid_signature_verifies_and_reports_key() -> None:
    key = new_key()
    sig = minisign.verify(MESSAGE, key.sign(MESSAGE, "hello"), [key.public])
    assert sig.key_id == key.secret.key_id
    assert sig.trusted_comment == "hello"


def test_second_key_in_the_list_is_used() -> None:
    main, backup = new_key(), new_key()
    minisign.verify(MESSAGE, backup.sign(MESSAGE), [main.public, backup.public])


def test_wrong_key_is_refused() -> None:
    signer, trusted = new_key(), new_key()
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE, signer.sign(MESSAGE), [trusted.public])


def test_same_key_id_but_different_key_is_refused() -> None:
    signer, other = new_key(), new_key()
    forged = minisign.PublicKey(key_id=signer.secret.key_id, raw=other.public.raw)
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE, signer.sign(MESSAGE), [forged])


def test_altered_message_is_refused() -> None:
    key = new_key()
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE + b" ", key.sign(MESSAGE), [key.public])


def test_altered_trusted_comment_is_refused() -> None:
    key = new_key()
    lines = key.sign(MESSAGE, "original").splitlines()
    lines[2] = "trusted comment: changed"
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE, "\n".join(lines) + "\n", [key.public])


def test_legacy_non_prehashed_signature_is_refused() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = new_key()
    private = Ed25519PrivateKey.from_private_bytes(key.secret.seed)
    raw = private.sign(MESSAGE)
    comment = "legacy"
    global_sig = private.sign(raw + comment.encode())
    text = (
        "untrusted comment: x\n"
        f"{base64.b64encode(b'Ed' + key.secret.key_id + raw).decode()}\n"
        f"trusted comment: {comment}\n{base64.b64encode(global_sig).decode()}\n"
    )
    with pytest.raises(minisign.MinisignError, match="legacy"):
        minisign.verify(MESSAGE, text, [key.public])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "untrusted comment: only one line\n",
        "untrusted comment: x\nnot-base64!!\ntrusted comment: y\nAAAA\n",
        "x" * (minisign.MAX_SIGNATURE_BYTES + 1),
    ],
)
def test_malformed_signatures_are_refused(text: str) -> None:
    key = new_key()
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE, text, [key.public])


def test_no_keys_means_no_verification() -> None:
    key = new_key()
    with pytest.raises(minisign.MinisignError):
        minisign.verify(MESSAGE, key.sign(MESSAGE), [])


@pytest.mark.parametrize("text", ["", "PLACEHOLDER", base64.b64encode(b"Ed" + b"\0" * 10).decode()])
def test_bad_public_keys_are_refused(text: str) -> None:
    with pytest.raises(minisign.MinisignError):
        minisign.parse_public_key(text)


def test_public_key_round_trip_with_the_tool() -> None:
    key = new_key()
    assert key.public.key_id == key.secret.key_id
    assert key.public.raw == key.secret.public
    assert signing_tool().key_id_hex(key.secret.key_id) == key.secret.key_id[::-1].hex().upper()
