"""Parse and verify a release's signed `update-manifest.json`.

The manifest is the only thing the updater trusts about a release: it names the app, the version,
the tag, and the exact size and SHA-256 of every installer. It is accepted only when its minisign
signature verifies with a public key compiled into this build (`update_keys.py`), and only when it
describes a release that is newer than both the running app and any manifest accepted before. See
`openspec/changes/add-verified-auto-updates/design.md` for the full rule list.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from searchmob_desktop import minisign
from searchmob_desktop.update import VersionTag
from searchmob_desktop.update_keys import UPDATE_PUBLIC_KEYS, is_placeholder

__all__ = [
    "APP_ID",
    "MAX_ASSET_BYTES",
    "MAX_MANIFEST_BYTES",
    "SCHEMA_VERSION",
    "ManifestAsset",
    "ManifestError",
    "UpdateManifest",
    "parse_manifest",
    "trusted_keys",
    "verify_manifest",
]

APP_ID: Final = "searchmob-desktop"
SCHEMA_VERSION: Final = 1
MAX_MANIFEST_BYTES: Final = 64 * 1024
# Hard ceiling for any installer. SearchMob's installers are well under 300 MiB.
MAX_ASSET_BYTES: Final = 512 * 1024 * 1024
_MAX_ASSETS: Final = 32

# Same character set the release workflow sanitizes asset names to; no leading dot, no separators.
# Always used with fullmatch (`$` alone would accept a trailing newline) and ASCII-only `\d`.
_ASSET_NAME_RE: Final = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,199}", re.ASCII)
_SHA256_RE: Final = re.compile(r"[0-9a-f]{64}", re.ASCII)
_PLAIN_TAG_RE: Final = re.compile(r"v\d{2}\.\d{2}\.\d{2}", re.ASCII)


class ManifestError(Exception):
    """The manifest or its signature is not acceptable. The message is safe to show the user."""


@dataclass(frozen=True, slots=True)
class ManifestAsset:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class UpdateManifest:
    version: VersionTag
    tag: str
    assets: tuple[ManifestAsset, ...]

    def asset(self, name: str) -> ManifestAsset | None:
        for entry in self.assets:
            if entry.name == name:
                return entry
        return None


def trusted_keys(
    entries: Iterable[tuple[str, str]] = UPDATE_PUBLIC_KEYS,
) -> tuple[minisign.PublicKey, ...]:
    """The usable compiled-in keys. Placeholders and malformed entries are skipped."""
    keys: list[minisign.PublicKey] = []
    for _name, value in entries:
        if is_placeholder(value):
            continue
        try:
            keys.append(minisign.parse_public_key(value))
        except minisign.MinisignError:
            continue
    return tuple(keys)


def _parse_asset(raw: Any) -> ManifestAsset:
    if not isinstance(raw, dict):
        raise ManifestError("The update manifest has a malformed asset entry.")
    name, size, digest = raw.get("name"), raw.get("size"), raw.get("sha256")
    if not isinstance(name, str) or not _ASSET_NAME_RE.fullmatch(name) or ".." in name:
        raise ManifestError("The update manifest names an asset unsafely.")
    # bool is an int subclass; refuse it explicitly.
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_ASSET_BYTES:
        raise ManifestError("The update manifest gives an asset an impossible size.")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        raise ManifestError("The update manifest has a malformed checksum.")
    return ManifestAsset(name=name, size=size, sha256=digest)


def parse_manifest(data: bytes) -> UpdateManifest:
    """Structural parse of manifest bytes. Does not check the signature or version ordering."""
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError("The update manifest is too large.")
    try:
        payload: Any = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("The update manifest is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise ManifestError("The update manifest is not a JSON object.")
    if payload.get("schema") != SCHEMA_VERSION:
        raise ManifestError("The update manifest uses an unknown format.")
    if payload.get("app") != APP_ID:
        raise ManifestError("The update manifest is for a different app.")
    tag, version_s = payload.get("tag"), payload.get("version")
    if not isinstance(tag, str) or not _PLAIN_TAG_RE.fullmatch(tag):
        raise ManifestError("The update manifest has a malformed tag.")
    if not isinstance(version_s, str):
        raise ManifestError("The update manifest has no version.")
    version = VersionTag.parse(version_s)
    if version is None or version.formatted() != version_s or f"v{version_s}" != tag:
        raise ManifestError("The update manifest's version does not match its tag.")
    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list) or not 0 < len(raw_assets) <= _MAX_ASSETS:
        raise ManifestError("The update manifest lists no usable assets.")
    assets = tuple(_parse_asset(item) for item in raw_assets)
    if len({a.name for a in assets}) != len(assets):
        raise ManifestError("The update manifest lists an asset twice.")
    return UpdateManifest(version=version, tag=tag, assets=assets)


def verify_manifest(
    manifest_bytes: bytes,
    signature_text: str,
    *,
    release_tag: str,
    current_code: int,
    highest_seen_code: int,
    keys: Iterable[minisign.PublicKey] | None = None,
) -> UpdateManifest:
    """Verify signature, identity, tag and ordering. Returns the manifest or raises ManifestError.

    `release_tag` is the GitHub release's `tag_name`; `current_code` the running version code;
    `highest_seen_code` the largest manifest version code accepted before (0 if none).
    """
    key_list = tuple(trusted_keys() if keys is None else keys)
    if not key_list:
        raise ManifestError("This build has no update signing key, so updates cannot be verified.")
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise ManifestError("The update manifest is too large.")
    try:
        minisign.verify(manifest_bytes, signature_text, key_list)
    except minisign.MinisignError as exc:
        raise ManifestError("The update's signature could not be verified.") from exc
    manifest = parse_manifest(manifest_bytes)
    if manifest.tag != release_tag:
        raise ManifestError("The update manifest belongs to a different release.")
    code = manifest.version.to_version_code()
    if code <= current_code:
        raise ManifestError("The update is not newer than the installed version.")
    if code < highest_seen_code:
        raise ManifestError("The update is older than one already seen; refusing a downgrade.")
    return manifest
