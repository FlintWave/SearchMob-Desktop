"""Installation detection, prepare (verify + download + stage), helpers, idle and bookkeeping."""

from __future__ import annotations

import base64
import os
import plistlib
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from searchmob_desktop import update_install
from searchmob_desktop.prefs import UserPreferences
from searchmob_desktop.update import VersionTag
from searchmob_desktop.update_download import UpdateDownloadError
from searchmob_desktop.update_install import (
    IDLE_QUIET_MS,
    MACOS_HELPER_SCRIPT,
    SERVED_POSTPONE_CAP_MS,
    Installation,
    InstallKind,
    Method,
    NoSignedManifest,
    PreparedUpdate,
    UpdateInstallError,
    apply_update,
    auto_install_blocked,
    choose_asset,
    detect_installation,
    is_idle,
    macos_helper_command,
    prepare_update,
    reconcile_attempt,
    stage_macos_bundle,
    update_in_progress,
    windows_helper_command,
    windows_helper_script,
)
from searchmob_desktop.update_manifest import ManifestError, parse_manifest
from tests.update.support import asset_url, code, manifest_bytes, new_key, release_info

# The real functions, captured before the autouse fixture in tests/conftest.py replaces them.
REAL_HANDOFF_PARENT = update_install.handoff_parent
REAL_MARKER_PATH = update_install.update_marker_path

TAG = "v26.12.01"
MSI = "SearchMob.Desktop-26.12.01.msi"
DMG = "SearchMob.Desktop-26.12.01.dmg"
DEB = "searchmob-desktop_26.12.01-1.ubuntu-noble_amd64.deb"
BODIES = {MSI: b"msi" * 100, DMG: b"dmg" * 100, DEB: b"deb" * 100}
CURRENT = code("26.11.02")

WIN_USER = Installation(
    InstallKind.WINDOWS_USER,
    Method.AUTO,
    root=Path(r"C:\Users\u\AppData\Local\Programs\SearchMob Desktop"),
    executable=Path(r"C:\Users\u\AppData\Local\Programs\SearchMob Desktop\SearchMob Desktop.exe"),
)


# --- detect_installation --------------------------------------------------------------------


def _bundle_pkg(base: Path) -> Path:
    pkg = base / "Contents" / "Resources" / "app" / "searchmob_desktop"
    pkg.mkdir(parents=True)
    return pkg


def test_flatpak_is_link_only(tmp_path: Path) -> None:
    inst = detect_installation(platform="linux", package_dir=tmp_path, environ={"FLATPAK_ID": "x"})
    assert (inst.kind, inst.method) == (InstallKind.FLATPAK, Method.LINK)
    marker = tmp_path / ".flatpak-info"
    marker.write_text("")
    inst = detect_installation(
        platform="linux", package_dir=tmp_path, environ={}, flatpak_info=marker
    )
    assert inst.kind is InstallKind.FLATPAK


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_source_or_pip_install_is_link_only(platform: str, tmp_path: Path) -> None:
    pkg = tmp_path / "site-packages" / "searchmob_desktop"
    pkg.mkdir(parents=True)
    inst = detect_installation(
        platform=platform,
        package_dir=pkg,
        environ={},
        flatpak_info=tmp_path / "none",
    )
    assert (inst.kind, inst.method) == (InstallKind.UNMANAGED, Method.LINK)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_macos_writable_bundle_is_auto(tmp_path: Path) -> None:
    bundle = tmp_path / "Applications" / "SearchMob Desktop.app"
    pkg = _bundle_pkg(bundle)
    inst = detect_installation(platform="darwin", package_dir=pkg, environ={}, uid=os.getuid())
    assert (inst.kind, inst.method, inst.root) == (InstallKind.MACOS_APP, Method.AUTO, bundle)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_macos_bundle_owned_by_someone_else_is_handoff(tmp_path: Path) -> None:
    pkg = _bundle_pkg(tmp_path / "SearchMob Desktop.app")
    inst = detect_installation(platform="darwin", package_dir=pkg, environ={}, uid=os.getuid() + 1)
    assert (inst.kind, inst.method) == (InstallKind.MACOS_APP, Method.HANDOFF)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_macos_translocated_bundle_is_handoff(tmp_path: Path) -> None:
    pkg = _bundle_pkg(tmp_path / "AppTranslocation" / "ABC" / "d" / "SearchMob Desktop.app")
    inst = detect_installation(platform="darwin", package_dir=pkg, environ={}, uid=os.getuid())
    assert inst.method is Method.HANDOFF


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a non-root user")
def test_macos_read_only_parent_is_handoff(tmp_path: Path) -> None:
    parent = tmp_path / "ro"
    pkg = _bundle_pkg(parent / "SearchMob Desktop.app")
    parent.chmod(0o555)
    try:
        inst = detect_installation(platform="darwin", package_dir=pkg, environ={}, uid=os.getuid())
    finally:
        parent.chmod(0o755)
    assert inst.method is Method.HANDOFF


def _windows_layout(base: Path) -> tuple[Path, Path]:
    root = base / "SearchMob Desktop"
    pkg = root / "app" / "searchmob_desktop"
    pkg.mkdir(parents=True)
    exe = root / "SearchMob Desktop.exe"
    exe.write_bytes(b"")
    return pkg, exe


def test_windows_per_user_install_is_auto(tmp_path: Path) -> None:
    local = tmp_path / "Local"
    pkg, exe = _windows_layout(local / "Programs")
    inst = detect_installation(
        platform="win32", package_dir=pkg, executable=exe, environ={"LOCALAPPDATA": str(local)}
    )
    assert (inst.kind, inst.method, inst.executable) == (InstallKind.WINDOWS_USER, Method.AUTO, exe)


def test_windows_per_machine_install_is_handoff(tmp_path: Path) -> None:
    pkg, exe = _windows_layout(tmp_path / "Program Files")
    inst = detect_installation(
        platform="win32",
        package_dir=pkg,
        executable=exe,
        environ={"LOCALAPPDATA": str(tmp_path / "Local")},
    )
    assert (inst.kind, inst.method) == (InstallKind.WINDOWS_MACHINE, Method.HANDOFF)


@pytest.mark.parametrize(
    "owner,kind",
    [
        ("/usr/bin/dpkg-query", InstallKind.LINUX_DEB),
        ("/usr/bin/rpm", InstallKind.LINUX_RPM),
        (None, InstallKind.UNMANAGED),
    ],
)
def test_linux_system_package_detection(
    owner: str | None, kind: InstallKind, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def runner(argv: Any) -> bool:
        calls.append(list(argv))
        return argv[0] == owner

    pkg = Path("/usr/lib/searchmob-desktop/app/searchmob_desktop")
    inst = detect_installation(
        platform="linux", package_dir=pkg, environ={}, runner=runner, flatpak_info=tmp_path / "none"
    )
    assert inst.kind is kind
    assert inst.method is (Method.LINK if owner is None else Method.HANDOFF)
    assert all(c[-1] == str(pkg / "__init__.py") for c in calls)


# --- choose_asset ---------------------------------------------------------------------------


def test_choose_asset_picks_the_single_match() -> None:
    manifest = parse_manifest(manifest_bytes(TAG, BODIES))
    assert choose_asset(manifest, WIN_USER).name == MSI  # type: ignore[union-attr]
    assert choose_asset(manifest, Installation(InstallKind.FLATPAK, Method.LINK)) is None


def test_choose_asset_refuses_ambiguity() -> None:
    manifest = parse_manifest(manifest_bytes(TAG, {MSI: b"a", "other.msi": b"b"}))
    assert choose_asset(manifest, WIN_USER) is None


# --- prepare_update -------------------------------------------------------------------------


@pytest.fixture
def private_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the default temp dir at tmp_path so the private download dirs can be inspected."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _serve(
    tag: str,
    data: bytes,
    sig: str,
    bodies: dict[str, bytes],
) -> None:
    respx.get(asset_url(tag, "update-manifest.json")).respond(200, content=data)
    respx.get(asset_url(tag, "update-manifest.json.minisig")).respond(200, text=sig)
    for name, body in bodies.items():
        respx.get(asset_url(tag, name)).respond(200, content=body)


async def _prepare(
    info: Any, keys: Any, installation: Installation = WIN_USER, **kw: Any
) -> PreparedUpdate:
    args: dict[str, Any] = {"current_code": CURRENT, "highest_seen_code": 0}
    args.update(kw)
    async with httpx.AsyncClient() as client:
        return await prepare_update(client, info, installation, keys=keys, **args)


@respx.mock
@pytest.mark.asyncio
async def test_prepare_downloads_and_verifies(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)
    prepared = await _prepare(release_info(TAG, list(BODIES)), [key.public])
    assert prepared.file.name == MSI
    assert prepared.file.read_bytes() == BODIES[MSI]
    assert prepared.workdir.parent == private_tmp
    assert prepared.version == VersionTag(26, 12, 1)
    prepared.discard()
    assert not prepared.workdir.exists()


@respx.mock
@pytest.mark.asyncio
async def test_release_without_manifest_is_link_only(private_tmp: Path) -> None:
    key = new_key()
    for name, body in BODIES.items():
        respx.get(asset_url(TAG, name)).respond(200, content=body)
    with pytest.raises(NoSignedManifest):
        await _prepare(release_info(TAG, list(BODIES), with_manifest=False), [key.public])
    assert list(private_tmp.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_unsigned_by_trusted_key_is_refused(private_tmp: Path) -> None:
    signer, trusted = new_key(), new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, signer.sign(data), BODIES)
    with pytest.raises(ManifestError):
        await _prepare(release_info(TAG, list(BODIES)), [trusted.public])
    assert list(private_tmp.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_garbage_signature_is_refused(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, "untrusted comment: x\nAAAA\n", BODIES)
    with pytest.raises(ManifestError):
        await _prepare(release_info(TAG, list(BODIES)), [key.public])


@respx.mock
@pytest.mark.asyncio
async def test_manifest_tag_must_match_release_tag(private_tmp: Path) -> None:
    key = new_key()
    other = "v26.12.02"
    data = manifest_bytes(TAG, BODIES)
    _serve(other, data, key.sign(data), BODIES)
    with pytest.raises(ManifestError, match="different release"):
        await _prepare(release_info(other, list(BODIES)), [key.public])


@respx.mock
@pytest.mark.asyncio
async def test_downgrade_is_refused(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)
    with pytest.raises(ManifestError, match="not newer"):
        await _prepare(release_info(TAG, list(BODIES)), [key.public], current_code=code("26.12.01"))
    with pytest.raises(ManifestError, match="downgrade"):
        await _prepare(
            release_info(TAG, list(BODIES)), [key.public], highest_seen_code=code("27.01.00")
        )


@respx.mock
@pytest.mark.asyncio
async def test_installer_hash_mismatch_is_refused_and_cleaned_up(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), {**BODIES, MSI: b"x" * len(BODIES[MSI])})
    with pytest.raises(UpdateDownloadError, match="checksum"):
        await _prepare(release_info(TAG, list(BODIES)), [key.public])
    assert list(private_tmp.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_installer_size_mismatch_is_refused(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), {**BODIES, MSI: BODIES[MSI] + b"more"})
    with pytest.raises(UpdateDownloadError, match="larger"):
        await _prepare(release_info(TAG, list(BODIES)), [key.public])
    assert list(private_tmp.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_manifest_listing_asset_missing_from_release_is_refused(private_tmp: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)
    with pytest.raises(UpdateInstallError):
        await _prepare(release_info(TAG, [DMG, DEB]), [key.public])


@pytest.mark.asyncio
async def test_link_installations_never_download() -> None:
    with pytest.raises(UpdateInstallError):
        await _prepare(
            release_info(TAG, list(BODIES)), [], Installation(InstallKind.FLATPAK, Method.LINK)
        )


@respx.mock
@pytest.mark.asyncio
async def test_macos_prepare_stages_the_bundle(private_tmp: Path, tmp_path: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)
    bundle = tmp_path / "Applications" / "SearchMob Desktop.app"
    seen: list[tuple[Path, Path, Path, VersionTag]] = []

    def stage(dmg: Path, work: Path, dst: Path, version: VersionTag) -> tuple[Path, Path]:
        seen.append((dmg, work, dst, version))
        return work / "new.app", work / "staging"

    mac = Installation(InstallKind.MACOS_APP, Method.AUTO, root=bundle)
    prepared = await _prepare(release_info(TAG, list(BODIES)), [key.public], mac, stage_macos=stage)
    assert prepared.file.name == DMG
    assert seen == [(prepared.file, prepared.workdir, bundle, VersionTag(26, 12, 1))]
    assert prepared.staged_app == prepared.workdir / "new.app"


@respx.mock
@pytest.mark.asyncio
async def test_macos_staging_failure_cleans_up(private_tmp: Path, tmp_path: Path) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)

    def stage(*_a: Any) -> tuple[Path, Path]:
        raise UpdateInstallError("nope")

    mac = Installation(InstallKind.MACOS_APP, Method.AUTO, root=tmp_path / "S.app")
    with pytest.raises(UpdateInstallError):
        await _prepare(release_info(TAG, list(BODIES)), [key.public], mac, stage_macos=stage)
    assert list(private_tmp.iterdir()) == []


# --- stage_macos_bundle (hdiutil / ditto faked) ---------------------------------------------


def _write_app(path: Path, bundle_id: str, version: str) -> None:
    (path / "Contents").mkdir(parents=True)
    with (path / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": bundle_id, "CFBundleShortVersionString": version}, fh)


class _FakeTools:
    def __init__(self, new_id: str = "org.flintwave.searchmob", new_version: str = "26.12.01"):
        self.calls: list[list[str]] = []
        self.new_id, self.new_version = new_id, new_version

    def __call__(self, argv: list[str], **_kw: Any) -> None:
        self.calls.append(argv)
        if argv[:2] == ["/usr/bin/hdiutil", "attach"]:
            mnt = Path(argv[argv.index("-mountpoint") + 1])
            _write_app(mnt / "SearchMob Desktop.app", self.new_id, self.new_version)
        elif argv[0] == "/usr/bin/ditto":
            shutil.copytree(argv[1], argv[2])


def _current_bundle(tmp_path: Path) -> Path:
    bundle = tmp_path / "Applications" / "SearchMob Desktop.app"
    _write_app(bundle, "org.flintwave.searchmob", "26.11.02")
    return bundle


def test_stage_macos_bundle_copies_next_to_current(tmp_path: Path) -> None:
    bundle = _current_bundle(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    fake = _FakeTools()
    staged, staging = stage_macos_bundle(
        work / "a.dmg", work, bundle, VersionTag(26, 12, 1), run=fake
    )
    assert staging.parent == bundle.parent and staging.name.startswith(".searchmob-update-")
    assert staged == staging / bundle.name and staged.is_dir()
    assert "-readonly" in fake.calls[0] and "-nobrowse" in fake.calls[0]
    assert fake.calls[-1][:2] == ["/usr/bin/hdiutil", "detach"]


@pytest.mark.parametrize(
    "fake,match",
    [
        (_FakeTools(new_id="com.evil.app"), "not SearchMob"),
        (_FakeTools(new_version="26.12.02"), "version"),
    ],
)
def test_stage_macos_bundle_refuses_wrong_app(tmp_path: Path, fake: _FakeTools, match: str) -> None:
    bundle = _current_bundle(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(UpdateInstallError, match=match):
        stage_macos_bundle(work / "a.dmg", work, bundle, VersionTag(26, 12, 1), run=fake)
    assert fake.calls[-1][:2] == ["/usr/bin/hdiutil", "detach"]
    assert [p.name for p in bundle.parent.iterdir()] == [bundle.name]


# --- helper commands ------------------------------------------------------------------------


def _prepared(inst: Installation, tmp_path: Path, **kw: Any) -> PreparedUpdate:
    manifest = parse_manifest(manifest_bytes(TAG, BODIES))
    return PreparedUpdate(
        manifest=manifest,
        installation=inst,
        workdir=tmp_path / "w",
        file=tmp_path / "w" / MSI,
        **kw,
    )


def test_macos_helper_passes_paths_as_arguments_not_code(tmp_path: Path) -> None:
    bundle = tmp_path / "Apps" / "Search $(rm -rf ~) Mob.app"
    inst = Installation(InstallKind.MACOS_APP, Method.AUTO, root=bundle)
    prepared = _prepared(
        inst, tmp_path, staged_app=tmp_path / "s" / "n.app", staging_dir=tmp_path / "s"
    )
    argv = macos_helper_command(1234, prepared)
    assert argv[:3] == ["/bin/sh", "-c", MACOS_HELPER_SCRIPT]
    assert argv[4:] == [
        "1234",
        str(tmp_path / "s" / "n.app"),
        str(bundle),
        str(tmp_path / "w"),
        str(tmp_path / "s"),
        "1",
        str(update_install.update_marker_path()),
    ]
    assert str(bundle) not in argv[2]
    assert macos_helper_command(1234, prepared, background=False)[9] == "0"


def test_macos_helper_requires_a_staged_bundle(tmp_path: Path) -> None:
    inst = Installation(InstallKind.MACOS_APP, Method.AUTO, root=tmp_path / "S.app")
    with pytest.raises(UpdateInstallError):
        macos_helper_command(1, _prepared(inst, tmp_path))


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None, reason="needs /bin/sh")
def test_macos_helper_script_swaps_bundles(tmp_path: Path) -> None:
    import subprocess

    dst = tmp_path / "Apps" / "S.app"
    dst.mkdir(parents=True)
    (dst / "old").write_text("old")
    staging = tmp_path / "Apps" / ".stage"
    new = staging / "S.app"
    new.mkdir(parents=True)
    (new / "new").write_text("new")
    work = tmp_path / "work"
    work.mkdir()
    log = tmp_path / "open.log"
    script = MACOS_HELPER_SCRIPT.replace("/usr/bin/open", f"echo >>{log}")
    marker = tmp_path / "marker.json"
    marker.write_text("{}")
    dead_pid = "999999999"
    subprocess.run(
        [
            *("/bin/sh", "-c", script, "x", dead_pid),
            *(str(new), str(dst), str(work), str(staging), "1", str(marker)),
        ],
        check=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert (dst / "new").exists() and not (dst / "old").exists()
    assert not staging.exists() and not work.exists()
    assert not marker.exists()
    # An automatic restart relaunches in the background, without taking focus.
    assert log.read_text().split() == ["-g", str(dst)]


def test_windows_helper_quotes_values_as_literals(tmp_path: Path) -> None:
    inst = Installation(
        InstallKind.WINDOWS_USER,
        Method.AUTO,
        root=Path("C:/Users/O'Brien/App"),
        executable=Path("C:/Users/O'Brien/App/SearchMob $env:X.exe"),
    )
    prepared = PreparedUpdate(
        manifest=parse_manifest(manifest_bytes(TAG, BODIES)),
        installation=inst,
        workdir=Path("C:/Temp/searchmob-update-ab'c"),
        file=Path("C:/Temp/searchmob-update-ab'c") / MSI,
    )
    script = windows_helper_script(42, prepared)
    assert "Wait-Process -Id 42 -Timeout 120" in script
    assert "'C:/Temp/searchmob-update-ab''c'" in script.replace("\\", "/")
    assert "SearchMob $env:X.exe'" in script.replace("\\", "/")
    assert "/qn" in script and "MSIINSTALLPERUSER=1" in script
    argv = windows_helper_command(42, prepared, system_root=r"C:\Windows")
    assert argv[0].replace("\\", "/").endswith("System32/WindowsPowerShell/v1.0/powershell.exe")
    assert argv[1:6] == [
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-EncodedCommand",
    ]
    assert base64.b64decode(argv[6]).decode("utf-16-le") == script


def test_windows_helper_refuses_double_quotes_in_paths() -> None:
    inst = Installation(
        InstallKind.WINDOWS_USER, Method.AUTO, root=Path("C:/A"), executable=Path("C:/A/a.exe")
    )
    prepared = PreparedUpdate(
        manifest=parse_manifest(manifest_bytes(TAG, BODIES)),
        installation=inst,
        workdir=Path('C:/T/x"y'),
        file=Path('C:/T/x"y') / MSI,
    )
    with pytest.raises(UpdateInstallError):
        windows_helper_script(1, prepared)


def test_apply_update_starts_a_detached_helper(tmp_path: Path) -> None:
    started: list[tuple[list[str], dict[str, Any]]] = []
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / MSI).write_bytes(b"x")
    (tmp_path / "n.app").mkdir()
    inst = Installation(InstallKind.MACOS_APP, Method.AUTO, root=tmp_path / "S.app")
    prepared = _prepared(inst, tmp_path, staged_app=tmp_path / "n.app", staging_dir=tmp_path / "s")
    apply_update(prepared, pid=7, popen=lambda argv, **kw: started.append((argv, kw)))
    argv, kw = started[0]
    assert argv[0] == "/bin/sh" and argv[4] == "7"
    assert kw["start_new_session"] is True and kw["close_fds"] is True

    started.clear()
    apply_update(
        _prepared(WIN_USER, tmp_path), pid=7, popen=lambda argv, **kw: started.append((argv, kw))
    )
    assert started[0][1]["creationflags"] != 0


@pytest.mark.parametrize(
    "inst",
    [
        Installation(InstallKind.WINDOWS_MACHINE, Method.HANDOFF),
        Installation(InstallKind.LINUX_DEB, Method.HANDOFF),
        Installation(InstallKind.FLATPAK, Method.LINK),
    ],
)
def test_apply_update_refuses_non_auto_installs(inst: Installation, tmp_path: Path) -> None:
    with pytest.raises(UpdateInstallError):
        apply_update(_prepared(inst, tmp_path), pid=1, popen=lambda *a, **k: None)


# --- idle, bookkeeping ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kw,idle",
    [
        ({}, True),
        ({"busy_ops": 1}, False),
        ({"served_in_flight": 1}, False),
        ({"modal_open": True}, False),
        ({"ms_since_input": IDLE_QUIET_MS - 1}, False),
        ({"ms_since_input": 0, "require_quiet": False}, True),
        ({"busy_ops": 1, "require_quiet": False}, False),
        ({"served_in_flight": 2, "require_quiet": False}, False),
        # The window in front of the user holds off an automatic restart, not Restart now.
        ({"window_in_use": True}, False),
        ({"window_in_use": True, "require_quiet": False}, True),
        # Browser requests hold off a restart only for so long (LAN mode can keep them coming).
        ({"served_in_flight": 1, "served_busy_ms": SERVED_POSTPONE_CAP_MS - 1}, False),
        ({"served_in_flight": 1, "served_busy_ms": SERVED_POSTPONE_CAP_MS}, True),
    ],
)
def test_restart_only_when_idle(kw: dict[str, Any], idle: bool) -> None:
    args: dict[str, Any] = {
        "busy_ops": 0,
        "served_in_flight": 0,
        "modal_open": False,
        "ms_since_input": IDLE_QUIET_MS,
    }
    args.update(kw)
    assert is_idle(**args) is idle


def test_failed_attempt_is_not_retried_automatically() -> None:
    prefs = UserPreferences(update_attempted_version="26.12.01")
    after = reconcile_attempt(prefs, CURRENT)
    assert after.update_attempted_version == ""
    assert after.update_failed_version == "26.12.01"
    assert auto_install_blocked(after, VersionTag(26, 12, 1))
    assert not auto_install_blocked(after, VersionTag(26, 12, 2))


def test_successful_attempt_clears_records() -> None:
    prefs = UserPreferences(update_attempted_version="26.12.01", update_failed_version="26.11.03")
    after = reconcile_attempt(prefs, code("26.12.01"))
    assert after.update_attempted_version == "" and after.update_failed_version == ""


def test_reconcile_without_records_is_a_no_op() -> None:
    prefs = UserPreferences()
    assert reconcile_attempt(prefs, CURRENT) is prefs


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinked_or_missing_staged_files_are_refused(tmp_path: Path) -> None:
    from searchmob_desktop.update_install import check_prepared

    work = tmp_path / "w"
    work.mkdir()
    real = work / MSI
    real.write_bytes(b"x")
    check_prepared(_prepared(WIN_USER, tmp_path))
    real.unlink()
    elsewhere = tmp_path / "elsewhere.msi"
    elsewhere.write_bytes(b"evil")
    real.symlink_to(elsewhere)
    with pytest.raises(UpdateInstallError):
        check_prepared(_prepared(WIN_USER, tmp_path))
    with pytest.raises(UpdateInstallError):
        apply_update(_prepared(WIN_USER, tmp_path), pid=1, popen=lambda *a, **k: None)
    real.unlink()
    with pytest.raises(UpdateInstallError):
        check_prepared(_prepared(WIN_USER, tmp_path))


def test_cleanup_leftovers_never_raises(tmp_path: Path) -> None:
    from searchmob_desktop.update_install import cleanup_leftovers

    mac = Installation(InstallKind.MACOS_APP, Method.AUTO, root=tmp_path / "missing" / "S.app")
    assert cleanup_leftovers(mac) >= 0


def test_idle_quiet_period_is_long() -> None:
    assert IDLE_QUIET_MS >= 10 * 60 * 1000


def _win_prepared(tmp_path: Path) -> PreparedUpdate:
    return PreparedUpdate(
        manifest=parse_manifest(manifest_bytes(TAG, BODIES)),
        installation=WIN_USER,
        workdir=Path(r"C:\Users\u\AppData\Local\Temp\searchmob-update-x"),
        file=Path(r"C:\Users\u\AppData\Local\Temp\searchmob-update-x") / MSI,
    )


def test_windows_helper_gives_up_if_the_app_is_still_running(tmp_path: Path) -> None:
    script = windows_helper_script(42, _win_prepared(tmp_path), marker=tmp_path / "m.json")
    lines = script.splitlines()
    wait = lines.index("Wait-Process -Id 42 -Timeout 120")
    install = next(i for i, line in enumerate(lines) if "Start-Process -FilePath $msiexec" in line)
    # Between the wait and the install: bail out if this or any other copy is still running.
    between = "\n".join(lines[wait:install])
    assert "if (Get-Process -Id 42) {" in between and "exit 1" in between
    assert "Where-Object { $_.Path -eq $exe }" in between
    assert "Wait-Process -Timeout 120" in between
    assert between.count("exit 1") == 2
    # The download folder (and its install.log) is removed only after a successful install.
    assert "$proc.ExitCode -eq 0 -or $proc.ExitCode -eq 3010" in script
    assert "Start-Process -FilePath $exe -WindowStyle Minimized" in script
    assert "-WindowStyle Minimized" not in windows_helper_script(
        42, _win_prepared(tmp_path), background=False
    )


def test_windows_download_folder_must_be_in_the_profile(tmp_path: Path) -> None:
    from searchmob_desktop.update_install import check_private_location

    env = {"USERPROFILE": str(tmp_path / "u"), "LOCALAPPDATA": str(tmp_path / "u" / "L")}
    check_private_location(
        tmp_path / "u" / "L" / "Temp" / "x", WIN_USER, platform="win32", environ=env
    )
    with pytest.raises(UpdateInstallError):
        check_private_location(tmp_path / "D" / "x", WIN_USER, platform="win32", environ=env)
    with pytest.raises(UpdateInstallError):
        check_private_location(tmp_path / "x", WIN_USER, platform="win32", environ={})
    check_private_location(tmp_path / "x", WIN_USER, platform="linux", environ={})


def test_apply_update_records_the_helper_until_it_finishes(tmp_path: Path) -> None:
    marker = tmp_path / "m.json"
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / MSI).write_bytes(b"x")

    class Helper:
        pid = os.getpid()  # alive for the test's duration

    apply_update(
        _prepared(WIN_USER, tmp_path), pid=7, popen=lambda *a, **k: Helper(), marker=marker
    )
    assert update_in_progress(marker)
    assert marker.exists()


def test_stale_update_markers_are_cleared(tmp_path: Path) -> None:
    import json
    import time

    marker = tmp_path / "m.json"
    assert not update_in_progress(marker)
    marker.write_text(json.dumps({"pid": 5, "started": time.time()}))
    assert update_in_progress(marker, pid_alive=lambda pid: True)
    # A crashed helper (dead pid) or an old marker never locks the user out.
    assert not update_in_progress(marker, pid_alive=lambda pid: False)
    assert not marker.exists()
    marker.write_text(json.dumps({"pid": 5, "started": time.time() - 3600}))
    assert not update_in_progress(marker, pid_alive=lambda pid: True)
    marker.write_text("not json")
    assert not update_in_progress(marker, pid_alive=lambda pid: True)
    assert not marker.exists()


def test_marker_path_is_in_the_config_folder() -> None:
    assert REAL_MARKER_PATH().name == "update-in-progress.json"


def test_handoff_folder_is_visible_and_under_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import platformdirs

    home = tmp_path / "home"
    downloads = home / "Downloads"
    downloads.mkdir(parents=True)
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda: str(downloads))
    assert REAL_HANDOFF_PARENT(home) == downloads.resolve()
    # A Downloads folder outside home (or missing) falls back to home itself, never /tmp.
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda: str(tmp_path / "elsewhere"))
    assert REAL_HANDOFF_PARENT(home) == home.resolve()


@respx.mock
@pytest.mark.asyncio
async def test_linux_packages_are_handed_off_from_a_visible_private_folder(
    private_tmp: Path,
) -> None:
    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    _serve(TAG, data, key.sign(data), BODIES)
    deb = Installation(InstallKind.LINUX_DEB, Method.HANDOFF)
    prepared = await _prepare(release_info(TAG, list(BODIES)), [key.public], deb)
    try:
        assert prepared.file.name == DEB
        assert prepared.workdir.parent == update_install.handoff_parent()
        assert prepared.workdir.name.startswith("SearchMob-update-")
        assert not prepared.workdir.name.startswith(".")
        if sys.platform != "win32":
            assert (prepared.workdir.stat().st_mode & 0o777) == 0o700
        assert private_tmp not in prepared.workdir.parents
    finally:
        prepared.discard()
    assert not prepared.workdir.exists()


@respx.mock
@pytest.mark.asyncio
async def test_cancelled_prepare_removes_the_partial_download(private_tmp: Path) -> None:
    import asyncio

    key = new_key()
    data = manifest_bytes(TAG, BODIES)
    respx.get(asset_url(TAG, "update-manifest.json")).respond(200, content=data)
    respx.get(asset_url(TAG, "update-manifest.json.minisig")).respond(200, text=key.sign(data))
    reached = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        reached.set()
        await asyncio.sleep(30)
        return httpx.Response(200, content=BODIES[MSI])

    respx.get(asset_url(TAG, MSI)).mock(side_effect=slow)
    task = asyncio.create_task(_prepare(release_info(TAG, list(BODIES)), [key.public]))
    await asyncio.wait_for(reached.wait(), 5)
    assert any(private_tmp.iterdir())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(private_tmp.iterdir()) == []


def test_failed_install_log_is_kept_and_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from searchmob_desktop.update_install import cleanup_leftovers, find_install_log

    root = tmp_path / "t"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    failed = root / "searchmob-update-failed"
    failed.mkdir()
    (failed / "install.log").write_text("MSI error 1603")
    plain = root / "searchmob-update-plain"
    plain.mkdir()
    old = time.time() - 2 * 3600
    for path in (failed, plain):
        os.utime(path, (old, old))
    cleanup_leftovers(WIN_USER)
    assert failed.exists() and not plain.exists()
    assert find_install_log(root) == failed / "install.log"
    # Once the log is a week old it goes too.
    week = time.time() - 8 * 24 * 3600
    os.utime(failed / "install.log", (week, week))
    os.utime(failed, (week, week))
    cleanup_leftovers(WIN_USER)
    assert not failed.exists()
