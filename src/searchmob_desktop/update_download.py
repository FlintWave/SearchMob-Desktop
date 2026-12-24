"""Bounded, verified downloads for the updater.

Every byte comes through `update.make_update_client()` (HTTPS to GitHub only, fixed generic UA, no
cookies). Small files (the manifest and its signature) are read into memory under a hard cap.
Installers stream into a private directory made with `tempfile.mkdtemp()` (random name, mode 0700
on POSIX), are hashed while streaming, stop as soon as they pass the size the signed manifest
promised, and are kept only if size and SHA-256 both match. On any failure the partial file is
deleted, so an unverified file never sits on disk under a name something could open.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Final

import httpx

from searchmob_desktop.update_manifest import MAX_ASSET_BYTES, ManifestAsset

__all__ = [
    "PRIVATE_DIR_PREFIX",
    "UpdateDownloadError",
    "download_asset",
    "fetch_small",
    "make_private_dir",
    "remove_tree",
]

PRIVATE_DIR_PREFIX: Final = "searchmob-update-"


class UpdateDownloadError(Exception):
    """A download or integrity check failed. Carries a user-facing message."""


def make_private_dir(parent: Path | None = None) -> Path:
    """Create a fresh, randomly named directory only this user can enter.

    `mkdtemp` already creates it 0700 on POSIX; the mode is re-checked so a directory other
    accounts could write to is never used.
    """
    path = Path(tempfile.mkdtemp(prefix=PRIVATE_DIR_PREFIX, dir=parent))
    if sys.platform != "win32":
        os.chmod(path, 0o700)
        if path.stat().st_mode & 0o777 != 0o700:
            remove_tree(path)
            raise UpdateDownloadError("Could not create a private folder for the update.")
    return path


def remove_tree(path: Path) -> None:
    """Best-effort recursive delete; never raises."""
    with contextlib.suppress(OSError):
        shutil.rmtree(path)


async def fetch_small(client: httpx.AsyncClient, url: str, max_bytes: int) -> bytes:
    """GET a small file fully into memory, refusing anything past `max_bytes`."""
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateDownloadError("An update file was unexpectedly large; aborting.")
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise UpdateDownloadError("Could not download the update information.") from exc
    return b"".join(chunks)


def _open_new_file(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags, 0o600)


async def download_asset(
    client: httpx.AsyncClient,
    url: str,
    expected: ManifestAsset,
    dest_dir: Path,
) -> Path:
    """Stream `url` into `dest_dir / expected.name` and verify it against the manifest entry.

    Raises `UpdateDownloadError` on a transport error, a body larger than `expected.size` (or the
    global cap), a short body, or a SHA-256 mismatch. The file is created exclusively (never
    following a symlink) and deleted on any failure.
    """
    limit = min(expected.size, MAX_ASSET_BYTES)
    path = dest_dir / expected.name
    if path.parent != dest_dir:
        raise UpdateDownloadError("The update file name is not safe.")
    hasher = hashlib.sha256()
    total = 0
    ok = False
    try:
        fd = _open_new_file(path)
    except OSError as exc:
        raise UpdateDownloadError("Could not save the update file.") from exc
    try:
        with os.fdopen(fd, "wb") as out:
            try:
                async with client.stream("GET", url) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise UpdateDownloadError(
                                "The download was larger than the signed manifest says; aborting."
                            )
                        hasher.update(chunk)
                        out.write(chunk)
            except httpx.HTTPError as exc:
                raise UpdateDownloadError("The update download failed.") from exc
        if total != expected.size:
            raise UpdateDownloadError("The download was incomplete; discarding it.")
        if hasher.hexdigest() != expected.sha256:
            raise UpdateDownloadError(
                "The downloaded file did not match the signed checksum; discarding it."
            )
        ok = True
    finally:
        if not ok:
            with contextlib.suppress(OSError):
                path.unlink()
    return path
