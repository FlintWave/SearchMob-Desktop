"""Download into a private temp dir, capped by and checked against the signed manifest."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

import httpx
import pytest
import respx

from searchmob_desktop.update_download import (
    PRIVATE_DIR_PREFIX,
    UpdateDownloadError,
    download_asset,
    fetch_small,
    make_private_dir,
    remove_leftovers,
    remove_tree,
)
from searchmob_desktop.update_manifest import ManifestAsset

URL = "https://objects.githubusercontent.com/dl/SearchMob.msi"
BODY = b"installer-bytes" * 1000


def _entry(
    body: bytes = BODY, *, size: int | None = None, name: str = "SearchMob.msi"
) -> ManifestAsset:
    return ManifestAsset(
        name=name,
        size=len(body) if size is None else size,
        sha256=hashlib.sha256(body).hexdigest(),
    )


# --- private dir ----------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_private_dir_is_new_owner_only_and_unpredictable(tmp_path: Path) -> None:
    a = make_private_dir(tmp_path)
    b = make_private_dir(tmp_path)
    try:
        assert a != b
        for d in (a, b):
            assert d.is_dir() and not d.is_symlink()
            assert d.name.startswith(PRIVATE_DIR_PREFIX)
            assert len(d.name) > len(PRIVATE_DIR_PREFIX) + 4  # random suffix
            assert stat.S_IMODE(d.stat().st_mode) == 0o700
            assert d.stat().st_uid == os.getuid()
    finally:
        remove_tree(a)
        remove_tree(b)
    assert not a.exists() and not b.exists()


def test_private_dir_defaults_to_the_system_temp_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    d = make_private_dir()
    try:
        assert d.parent == tmp_path
    finally:
        remove_tree(d)


# --- download_asset -------------------------------------------------------------------------


@respx.mock
@pytest.mark.asyncio
async def test_download_matching_size_and_hash(tmp_path: Path) -> None:
    respx.get(URL).respond(200, content=BODY)
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        path = await download_asset(client, URL, _entry(), dest)
    assert path == dest / "SearchMob.msi"
    assert path.read_bytes() == BODY
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@respx.mock
@pytest.mark.asyncio
async def test_hash_mismatch_is_refused_and_file_removed(tmp_path: Path) -> None:
    respx.get(URL).respond(200, content=b"x" * len(BODY))
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError, match="checksum"):
            await download_asset(client, URL, _entry(), dest)
    assert list(dest.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_body_larger_than_manifest_size_is_aborted(tmp_path: Path) -> None:
    respx.get(URL).respond(200, content=BODY + b"extra")
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError, match="larger"):
            await download_asset(client, URL, _entry(), dest)
    assert list(dest.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_short_body_is_refused(tmp_path: Path) -> None:
    respx.get(URL).respond(200, content=BODY[:-1])
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError, match="incomplete"):
            await download_asset(client, URL, _entry(), dest)
    assert list(dest.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_size_cap_applies_even_if_manifest_claims_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from searchmob_desktop import update_download

    monkeypatch.setattr(update_download, "MAX_ASSET_BYTES", 10)
    respx.get(URL).respond(200, content=BODY)
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError, match="larger"):
            await download_asset(client, URL, _entry(), dest)


@respx.mock
@pytest.mark.asyncio
async def test_http_error_is_refused(tmp_path: Path) -> None:
    respx.get(URL).respond(404)
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError):
            await download_asset(client, URL, _entry(), dest)
    assert list(dest.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
@respx.mock
@pytest.mark.asyncio
async def test_existing_file_or_symlink_is_never_written_through(tmp_path: Path) -> None:
    respx.get(URL).respond(200, content=BODY)
    dest = make_private_dir(tmp_path)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (dest / "SearchMob.msi").symlink_to(victim)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError):
            await download_asset(client, URL, _entry(), dest)
    assert victim.read_bytes() == b"keep"


# --- fetch_small ----------------------------------------------------------------------------


@respx.mock
@pytest.mark.asyncio
async def test_fetch_small_returns_body_within_cap() -> None:
    respx.get(URL).respond(200, content=b"small")
    async with httpx.AsyncClient() as client:
        assert await fetch_small(client, URL, 10) == b"small"


@respx.mock
@pytest.mark.asyncio
async def test_fetch_small_refuses_body_over_cap() -> None:
    respx.get(URL).respond(200, content=b"x" * 11)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError):
            await fetch_small(client, URL, 10)


@respx.mock
@pytest.mark.asyncio
async def test_fetch_small_refuses_http_error() -> None:
    respx.get(URL).respond(500)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError):
            await fetch_small(client, URL, 10)


@respx.mock
@pytest.mark.asyncio
async def test_overall_deadline_aborts_a_slow_download(tmp_path: Path) -> None:
    import asyncio

    async def _slow(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, content=BODY)

    respx.get(URL).mock(side_effect=_slow)
    dest = make_private_dir(tmp_path)
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpdateDownloadError, match="too long"):
            await download_asset(client, URL, _entry(), dest, deadline_s=0.05)
        with pytest.raises(UpdateDownloadError, match="too long"):
            await fetch_small(client, URL, 10, deadline_s=0.05)
    assert list(dest.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_remove_leftovers_only_removes_old_owned_updater_dirs(tmp_path: Path) -> None:
    old = make_private_dir(tmp_path)
    fresh = make_private_dir(tmp_path)
    other = tmp_path / "unrelated-dir"
    other.mkdir()
    link = tmp_path / f"{PRIVATE_DIR_PREFIX}link"
    link.symlink_to(other)
    past = 1_000_000.0
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    removed = remove_leftovers([tmp_path], now=past + 7200)
    assert removed == 1
    assert not old.exists()
    assert fresh.exists() and other.exists() and link.is_symlink()
