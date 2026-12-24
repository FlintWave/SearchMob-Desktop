"""Public keys that sign SearchMob Desktop update manifests.

A release's `update-manifest.json.minisig` must be signed by one of these keys or the updater
refuses it. `main` signs every release; `backup` is kept offline and exists so the main key can be
rotated (ship a release signed by the current key that adds the new one, then retire the old one).

PLACEHOLDERS: the values below are not keys. Until the owner replaces them with the two public
keys printed by `python tools/update_signing.py keygen`, the verifier skips them, every update is
refused (the app shows the release page instead), and the release workflow's verify step fails.
This module must stay importable with only the standard library, because the release tooling loads
it by file path.
"""

from __future__ import annotations

from typing import Final

__all__ = ["PLACEHOLDER_PREFIX", "UPDATE_PUBLIC_KEYS", "is_placeholder"]

PLACEHOLDER_PREFIX: Final = "PLACEHOLDER-"

# (name, minisign public key base64 line). Names are only for logs and docs.
UPDATE_PUBLIC_KEYS: Final[tuple[tuple[str, str], ...]] = (
    ("main", "PLACEHOLDER-PASTE-MAIN-PUBLIC-KEY-HERE"),
    ("backup", "PLACEHOLDER-PASTE-BACKUP-PUBLIC-KEY-HERE"),
)


def is_placeholder(value: str) -> bool:
    return value.strip().startswith(PLACEHOLDER_PREFIX)
