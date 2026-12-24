"""Bounded, verified downloads for the updater.

Every byte comes through `update.make_update_client()` (HTTPS to GitHub only, fixed generic UA, no
cookies). Small files (the manifest and its signature) are read into memory under a hard cap.
Installers stream into a private directory made with `tempfile.mkdtemp()` (random name, mode 0700
on POSIX), are hashed while streaming, stop as soon as they pass the size the signed manifest
promised, and are kept only if size and SHA-256 both match. On any failure the partial file is
deleted, so an unverified file never sits on disk under a name something could open.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Final

import httpx

from searchmob_desktop.update_manifest import MAX_ASSET_BYTES, ManifestAsset

__all__ = [
    "ASSET_DEADLINE_S",
    "PRIVATE_DIR_PREFIX",
    "SMALL_DEADLINE_S",
    "UpdateDownloadError",
    "download_asset",
    "fetch_small",
    "make_private_dir",
    "remove_leftovers",
    "remove_tree",
]

PRIVATE_DIR_PREFIX: Final = "searchmob-update-"
# Whole-transfer deadlines, on top of the client's per-read timeout, so a server trickling bytes
# cannot keep a download (and the busy state that blocks restarts) open forever.
SMALL_DEADLINE_S: Final = 60.0
ASSET_DEADLINE_S: Final = 30 * 60.0
# Leftover private folders older than this are removed at startup (an interrupted download, or a
# staged update the app quit before applying).
LEFTOVER_AGE_S: Final = 3600.0


class UpdateDownloadError(Exception):
    """A download or integrity check failed. Carries a user-facing message."""


def make_private_dir(parent: Path | None = None, *, prefix: str = PRIVATE_DIR_PREFIX) -> Path:
    """Create a fresh, randomly named directory only this user can enter.

    `mkdtemp` already creates it 0700 on POSIX; the mode is re-checked so a directory other
    accounts could write to is never used.
    """
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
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


async def fetch_small(
    client: httpx.AsyncClient, url: str, max_bytes: int, *, deadline_s: float = SMALL_DEADLINE_S
) -> bytes:
    """GET a small file fully into memory, refusing anything past `max_bytes` or `deadline_s`."""
    try:
        async with asyncio.timeout(deadline_s), client.stream("GET", url) as response:
            response.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateDownloadError("An update file was unexpectedly large; aborting.")
                chunks.append(chunk)
    except TimeoutError as exc:
        raise UpdateDownloadError("Downloading the update information took too long.") from exc
    except httpx.HTTPError as exc:
        raise UpdateDownloadError("Could not download the update information.") from exc
    return b"".join(chunks)


def remove_leftovers(
    parents: list[Path] | None = None,
    *,
    prefixes: tuple[str, ...] = (PRIVATE_DIR_PREFIX,),
    max_age_s: float = LEFTOVER_AGE_S,
    now: float | None = None,
) -> int:
    """Delete old updater folders this user owns in `parents` (default: the temp dir).

    Only real directories (not symlinks) whose name starts with one of `prefixes`, owned by the
    current user on POSIX, and not modified for `max_age_s`. Returns how many were removed.
    """
    roots = parents if parents is not None else [Path(tempfile.gettempdir())]
    cutoff = (time.time() if now is None else now) - max_age_s
    uid = os.getuid() if hasattr(os, "getuid") else None
    removed = 0
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.name.startswith(prefixes):
                continue
            try:
                info = entry.lstat()
            except OSError:
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            if uid is not None and info.st_uid != uid:
                continue
            if info.st_mtime > cutoff:
                continue
            remove_tree(entry)
            removed += 1
    return removed


def _open_new_file(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags, 0o600)


async def download_asset(
    client: httpx.AsyncClient,
    url: str,
    expected: ManifestAsset,
    dest_dir: Path,
    *,
    deadline_s: float = ASSET_DEADLINE_S,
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
                async with asyncio.timeout(deadline_s), client.stream("GET", url) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise UpdateDownloadError(
                                "The download was larger than the signed manifest says; aborting."
                            )
                        hasher.update(chunk)
                        out.write(chunk)
            except TimeoutError as exc:
                raise UpdateDownloadError("The update download took too long.") from exc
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
