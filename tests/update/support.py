"""Shared helpers for the updater tests: throwaway keys, signed manifests, fake releases.

Every key here is generated at test time and lives only in memory. The signing tool under
`tools/` is not a package, so it is loaded by file path.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from searchmob_desktop import minisign
from searchmob_desktop.update import (
    MANIFEST_ASSET_NAME,
    MANIFEST_SIGNATURE_ASSET_NAME,
    ReleaseAsset,
    UpdateInfo,
    VersionTag,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = "https://github.com/FlintWave/SearchMob-Desktop/releases/download"


@cache
def signing_tool() -> ModuleType:
    return load_tool("update_signing")


def load_tool(name: str) -> ModuleType:
    path = REPO_ROOT / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_searchmob_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class ThrowawayKey:
    secret: Any  # tools/update_signing.SecretKey
    public_text: str

    @property
    def public(self) -> minisign.PublicKey:
        return minisign.parse_public_key(self.public_text)

    def sign(self, message: bytes, trusted_comment: str = "test") -> str:
        return str(signing_tool().sign_bytes(self.secret, message, trusted_comment))


def new_key() -> ThrowawayKey:
    tool = signing_tool()
    secret = tool.generate_key()
    return ThrowawayKey(
        secret=secret, public_text=tool.encode_public_key(secret.key_id, secret.public)
    )


def manifest_bytes(
    tag: str,
    assets: dict[str, bytes],
    *,
    version: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> bytes:
    data: dict[str, Any] = {
        "schema": 1,
        "app": "searchmob-desktop",
        "version": version if version is not None else tag.removeprefix("v"),
        "tag": tag,
        "assets": [
            {"name": name, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            for name, body in assets.items()
        ],
    }
    if overrides:
        data.update(overrides)
    return json.dumps(data, indent=2, sort_keys=True).encode()


def asset_url(tag: str, name: str) -> str:
    return f"{BASE_URL}/{tag}/{name}"


def release_info(tag: str, names: list[str], *, with_manifest: bool = True) -> UpdateInfo:
    parsed = VersionTag.parse(tag)
    assert parsed is not None
    all_names = list(names)
    if with_manifest:
        all_names += [MANIFEST_ASSET_NAME, MANIFEST_SIGNATURE_ASSET_NAME]
    return UpdateInfo(
        latest_version=parsed,
        release_url=f"https://github.com/FlintWave/SearchMob-Desktop/releases/tag/{tag}",
        assets=tuple(ReleaseAsset(name=n, download_url=asset_url(tag, n)) for n in all_names),
        tag=tag,
    )


def code(version: str) -> int:
    parsed = VersionTag.parse(version)
    assert parsed is not None
    return parsed.to_version_code()
