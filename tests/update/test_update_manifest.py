"""Signed update manifest: what the app accepts and what it refuses."""

from __future__ import annotations

from typing import Any

import pytest

from searchmob_desktop import update_keys
from searchmob_desktop.update_manifest import (
    MAX_ASSET_BYTES,
    MAX_MANIFEST_BYTES,
    ManifestError,
    parse_manifest,
    trusted_keys,
    verify_manifest,
)
from tests.update.support import code, manifest_bytes, new_key

TAG = "v26.12.01"
ASSETS = {"SearchMob.Desktop-26.12.01.msi": b"msi-bytes", "SearchMob.Desktop-26.12.01.dmg": b"dmg"}
CURRENT = code("26.11.02")


def _verify(data: bytes, sig: str, keys: Any, **kw: Any) -> Any:
    args: dict[str, Any] = {"release_tag": TAG, "current_code": CURRENT, "highest_seen_code": 0}
    args.update(kw)
    return verify_manifest(data, sig, keys=keys, **args)


def test_valid_manifest_is_accepted() -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    manifest = _verify(data, key.sign(data), [key.public])
    assert manifest.tag == TAG
    assert manifest.version.formatted() == "26.12.01"
    assert {a.name for a in manifest.assets} == set(ASSETS)


def test_bad_signature_is_refused() -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    sig = key.sign(data)
    tampered = manifest_bytes(TAG, {**ASSETS, "SearchMob.Desktop-26.12.01.msi": b"evil"})
    assert tampered != data
    with pytest.raises(ManifestError, match="signature"):
        _verify(tampered, sig, [key.public])


def test_signature_by_an_untrusted_key_is_refused() -> None:
    signer, trusted = new_key(), new_key()
    data = manifest_bytes(TAG, ASSETS)
    with pytest.raises(ManifestError, match="signature"):
        _verify(data, signer.sign(data), [trusted.public])


def test_backup_key_is_accepted() -> None:
    main, backup = new_key(), new_key()
    data = manifest_bytes(TAG, ASSETS)
    _verify(data, backup.sign(data), [main.public, backup.public])


def test_manifest_for_another_release_tag_is_refused() -> None:
    # A validly signed older manifest replayed onto a newer release's assets.
    key = new_key()
    data = manifest_bytes("v26.12.02", ASSETS)
    with pytest.raises(ManifestError, match="different release"):
        _verify(data, key.sign(data), [key.public])


@pytest.mark.parametrize("current", ["26.12.01", "26.12.02", "27.01.00"])
def test_not_newer_than_running_version_is_refused(current: str) -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    with pytest.raises(ManifestError, match="not newer"):
        _verify(data, key.sign(data), [key.public], current_code=code(current))


def test_older_than_highest_seen_is_refused() -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    with pytest.raises(ManifestError, match="downgrade"):
        _verify(data, key.sign(data), [key.public], highest_seen_code=code("26.12.02"))


def test_equal_to_highest_seen_is_accepted() -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    _verify(data, key.sign(data), [key.public], highest_seen_code=code("26.12.01"))


def test_no_trusted_keys_refuses_everything() -> None:
    key = new_key()
    data = manifest_bytes(TAG, ASSETS)
    with pytest.raises(ManifestError, match="no update signing key"):
        _verify(data, key.sign(data), [])


def test_compiled_in_placeholders_are_not_keys() -> None:
    placeholders = [
        (n, v) for n, v in update_keys.UPDATE_PUBLIC_KEYS if update_keys.is_placeholder(v)
    ]
    assert trusted_keys(placeholders) == ()
    key = new_key()
    assert trusted_keys([("main", "PLACEHOLDER-X"), ("backup", key.public_text)]) == (key.public,)


def test_oversized_manifest_is_refused_before_parsing() -> None:
    key = new_key()
    data = b" " * (MAX_MANIFEST_BYTES + 1)
    with pytest.raises(ManifestError, match="too large"):
        _verify(data, key.sign(data), [key.public])


@pytest.mark.parametrize(
    "overrides",
    [
        {"schema": 2},
        {"app": "someone-else"},
        {"tag": "v26.12.01-rc.1"},
        {"version": "26.12.1"},
        {"version": "26.12.02"},
        {"assets": []},
        {"assets": [{"name": "../evil.msi", "size": 1, "sha256": "0" * 64}]},
        {"assets": [{"name": ".hidden", "size": 1, "sha256": "0" * 64}]},
        {"assets": [{"name": "a/b.msi", "size": 1, "sha256": "0" * 64}]},
        {"assets": [{"name": "a.msi", "size": 0, "sha256": "0" * 64}]},
        {"assets": [{"name": "a.msi", "size": True, "sha256": "0" * 64}]},
        {"assets": [{"name": "a.msi", "size": MAX_ASSET_BYTES + 1, "sha256": "0" * 64}]},
        {"assets": [{"name": "a.msi", "size": 1, "sha256": "A" * 64}]},
        {"assets": [{"name": "a.msi", "size": 1, "sha256": "0" * 63}]},
        {
            "assets": [
                {"name": "a.msi", "size": 1, "sha256": "0" * 64},
                {"name": "a.msi", "size": 2, "sha256": "1" * 64},
            ]
        },
    ],
)
def test_malformed_manifests_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ManifestError):
        parse_manifest(manifest_bytes(TAG, ASSETS, overrides=overrides))


def test_not_json_is_refused() -> None:
    with pytest.raises(ManifestError):
        parse_manifest(b"\xff\xfe not json")
