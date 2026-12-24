"""Install a verified update where the platform allows it, else hand off or link.

How SearchMob was installed decides what the updater may do:

* macOS `.app` in a folder the user can write (not translocated, not on a disk image): AUTO. The
  `.dmg` is mounted read-only into the private download folder, the new bundle is checked (same
  bundle id, same version as the signed manifest) and copied with `ditto` into a hidden staging
  folder next to the current bundle; after SearchMob quits a detached helper swaps the two with
  renames and relaunches.
* Windows per-user MSI install (under `%LOCALAPPDATA%`): AUTO. After SearchMob quits a detached
  helper runs `msiexec /qn` for the current user and relaunches.
* Windows per-machine, macOS bundles we cannot replace, Linux `.deb` / `.rpm`: HANDOFF. These need
  administrator rights, which the app never takes itself; the verified package is opened in the
  system installer, which asks. Linux packages are kept in a visible folder under the user's
  Downloads (sandboxed installers such as the snap App Center cannot see /tmp).
* Flatpak and pip/source installs: LINK. The release page opens instead.

Helpers never get a shell string built from paths. The macOS helper is a fixed `/bin/sh -c` script
taking paths as positional parameters. The Windows helper is a fixed PowerShell script whose values
are inserted as single-quoted literals and sent with `-EncodedCommand`. Every tool is called by
absolute path.

While a helper runs, a marker file (`update_marker_path()`) holds its process id, and a starting
copy of SearchMob refuses to run until the helper is done (see `update_in_progress`). The GUI also
holds a single-instance lock, so a second copy cannot start in the middle of an update.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

import httpx
import platformdirs

from searchmob_desktop.minisign import MAX_SIGNATURE_BYTES, PublicKey
from searchmob_desktop.prefs import UserPreferences
from searchmob_desktop.update import UpdateInfo, VersionTag
from searchmob_desktop.update_download import (
    PRIVATE_DIR_PREFIX,
    UpdateDownloadError,
    download_asset,
    fetch_small,
    make_private_dir,
    remove_leftovers,
    remove_tree,
)
from searchmob_desktop.update_manifest import (
    MAX_MANIFEST_BYTES,
    ManifestAsset,
    ManifestError,
    UpdateManifest,
    verify_manifest,
)

__all__ = [
    "HANDOFF_DIR_PREFIX",
    "IDLE_QUIET_MS",
    "SERVED_POSTPONE_CAP_MS",
    "InstallKind",
    "Installation",
    "Method",
    "NoSignedManifest",
    "PreparedUpdate",
    "UpdateInstallError",
    "apply_update",
    "auto_install_blocked",
    "check_prepared",
    "choose_asset",
    "cleanup_leftovers",
    "detect_installation",
    "find_install_log",
    "handoff_parent",
    "is_idle",
    "macos_helper_command",
    "prepare_update",
    "reconcile_attempt",
    "stage_macos_bundle",
    "update_in_progress",
    "update_marker_path",
    "windows_helper_command",
]

# No keyboard or mouse input for this long before an automatic restart.
IDLE_QUIET_MS: Final = 10 * 60 * 1000
# Requests served to browsers (LAN mode can keep them coming) postpone an automatic restart for
# at most this long; after that they no longer count as work in progress.
SERVED_POSTPONE_CAP_MS: Final = 30 * 60 * 1000
# A helper marker older than this is stale whatever its process id says.
MARKER_MAX_AGE_S: Final = 15 * 60.0
# Prefix of the visible folder a Linux package is handed to the system installer from.
HANDOFF_DIR_PREFIX: Final = "SearchMob-update-"
# Hand-off folders are kept this long, so the system installer can still read the package.
HANDOFF_KEEP_S: Final = 24 * 3600.0
# A folder holding a failed install's log is kept this long so the failure can be looked into.
FAILED_LOG_KEEP_S: Final = 7 * 24 * 3600.0
INSTALL_LOG_NAME: Final = "install.log"

_HDIUTIL: Final = "/usr/bin/hdiutil"
_DITTO: Final = "/usr/bin/ditto"
_OPEN: Final = "/usr/bin/open"
_SH: Final = "/bin/sh"
_DPKG_QUERY: Final = "/usr/bin/dpkg-query"
_RPM: Final = "/usr/bin/rpm"
# Prefix of the hidden staging folder made next to the macOS bundle.
MACOS_STAGING_PREFIX: Final = ".searchmob-update-"


class InstallKind(StrEnum):
    MACOS_APP = "macos-app"
    WINDOWS_USER = "windows-user"
    WINDOWS_MACHINE = "windows-machine"
    LINUX_DEB = "linux-deb"
    LINUX_RPM = "linux-rpm"
    FLATPAK = "flatpak"
    UNMANAGED = "unmanaged"


class Method(StrEnum):
    AUTO = "auto"
    HANDOFF = "handoff"
    LINK = "link"


_SUFFIX: Final[Mapping[InstallKind, str]] = {
    InstallKind.MACOS_APP: ".dmg",
    InstallKind.WINDOWS_USER: ".msi",
    InstallKind.WINDOWS_MACHINE: ".msi",
    InstallKind.LINUX_DEB: ".deb",
    InstallKind.LINUX_RPM: ".rpm",
}


class UpdateInstallError(Exception):
    """Staging or starting the install failed. The message is safe to show the user."""


class NoSignedManifest(Exception):
    """The release has no signed manifest (for example one made before signing existed)."""


@dataclass(frozen=True, slots=True)
class Installation:
    kind: InstallKind
    method: Method
    # macOS: the .app bundle. Windows: the install folder. Linux packages: the app folder.
    root: Path | None = None
    # Windows: the app's .exe, used to relaunch.
    executable: Path | None = None

    @property
    def asset_suffix(self) -> str | None:
        return _SUFFIX.get(self.kind) if self.method is not Method.LINK else None


@dataclass(frozen=True, slots=True)
class PreparedUpdate:
    manifest: UpdateManifest
    installation: Installation
    workdir: Path
    file: Path
    # macOS only: the new bundle, already copied next to the current one.
    staged_app: Path | None = None
    staging_dir: Path | None = None

    @property
    def version(self) -> VersionTag:
        return self.manifest.version

    def discard(self) -> None:
        remove_tree(self.workdir)
        if self.staging_dir is not None:
            remove_tree(self.staging_dir)


# --- Detection --------------------------------------------------------------------------------

Runner = Callable[[Sequence[str]], bool]


def _run_quiet(argv: Sequence[str]) -> bool:
    """Run a query command; True when it exits 0. Never raises."""
    try:
        result = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _is_relative_to(path: Path, base: str | None) -> bool:
    if not base:
        return False
    try:
        return os.path.normcase(str(path)).startswith(os.path.normcase(str(Path(base))) + os.sep)
    except (OSError, ValueError):
        return False


def _windows_app_exe(root: Path, executable: Path) -> Path | None:
    if executable.parent == root and executable.suffix.lower() == ".exe":
        return executable
    with contextlib.suppress(OSError):
        candidates = [
            p
            for p in root.iterdir()
            if p.suffix.lower() == ".exe" and not p.name.lower().startswith("python")
        ]
        if len(candidates) == 1:
            return candidates[0]
    return None


def _macos_bundle_replaceable(bundle: Path, uid: int) -> bool:
    text = str(bundle)
    if "/AppTranslocation/" in text or text.startswith("/Volumes/"):
        return False
    try:
        if bundle.stat().st_uid != uid:
            return False
    except OSError:
        return False
    return os.access(bundle.parent, os.W_OK | os.X_OK) and os.access(bundle, os.W_OK | os.X_OK)


def detect_installation(
    *,
    platform: str = sys.platform,
    package_dir: Path | None = None,
    executable: Path | None = None,
    environ: Mapping[str, str] | None = None,
    uid: int | None = None,
    runner: Runner = _run_quiet,
    flatpak_info: Path = Path("/.flatpak-info"),
) -> Installation:
    """Work out how the running copy was installed and what the updater may do with it.

    Briefcase bundles keep the package at `<root>/app/searchmob_desktop`; anything else (pip,
    pipx, a source checkout) is UNMANAGED and gets the release page.
    """
    pkg = (package_dir or Path(__file__).resolve().parent).resolve()
    exe = executable or Path(sys.executable)
    env = os.environ if environ is None else environ

    if platform.startswith("linux") and (env.get("FLATPAK_ID") or flatpak_info.exists()):
        return Installation(InstallKind.FLATPAK, Method.LINK)
    if pkg.parent.name != "app":
        return Installation(InstallKind.UNMANAGED, Method.LINK)
    root = pkg.parent.parent

    if platform == "darwin":
        bundle = next((p for p in (root, *root.parents) if p.suffix == ".app"), None)
        if bundle is None:
            return Installation(InstallKind.UNMANAGED, Method.LINK)
        my_uid = uid if uid is not None else int(getattr(os, "getuid", lambda: -1)())
        method = Method.AUTO if _macos_bundle_replaceable(bundle, my_uid) else Method.HANDOFF
        return Installation(InstallKind.MACOS_APP, method, root=bundle)

    if platform.startswith("win"):
        app_exe = _windows_app_exe(root, exe)
        if _is_relative_to(root, env.get("LOCALAPPDATA")) and app_exe is not None:
            return Installation(
                InstallKind.WINDOWS_USER, Method.AUTO, root=root, executable=app_exe
            )
        return Installation(
            InstallKind.WINDOWS_MACHINE, Method.HANDOFF, root=root, executable=app_exe
        )

    if platform.startswith("linux") and str(root).startswith("/usr/"):
        probe = str(pkg / "__init__.py")
        if runner([_DPKG_QUERY, "-S", probe]):
            return Installation(InstallKind.LINUX_DEB, Method.HANDOFF, root=root)
        if runner([_RPM, "-qf", probe]):
            return Installation(InstallKind.LINUX_RPM, Method.HANDOFF, root=root)
    return Installation(InstallKind.UNMANAGED, Method.LINK)


def choose_asset(manifest: UpdateManifest, installation: Installation) -> ManifestAsset | None:
    """The single manifest asset for this installation, or None when absent or ambiguous."""
    suffix = installation.asset_suffix
    if suffix is None:
        return None
    matches = [a for a in manifest.assets if a.name.lower().endswith(suffix)]
    return matches[0] if len(matches) == 1 else None


def handoff_parent(home: Path | None = None) -> Path:
    """The visible folder a Linux package is handed off from: Downloads, else the home folder.

    Not /tmp: the snap App Center and other sandboxed installers cannot read it.
    """
    home_dir = (home or Path.home()).resolve()
    with contextlib.suppress(Exception):
        downloads = Path(platformdirs.user_downloads_dir()).resolve()
        if downloads.is_dir() and downloads != home_dir and home_dir in downloads.parents:
            return downloads
    return home_dir


def check_private_location(
    workdir: Path,
    installation: Installation,
    *,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> None:
    """On Windows, refuse a download folder outside the user's own profile.

    `mkdtemp` cannot set Windows permissions; a folder under the profile inherits ACLs that keep
    other accounts out, one elsewhere (a redirected TEMP) might not.
    """
    if not platform.startswith("win"):
        return
    env = os.environ if environ is None else environ
    if not any(_is_relative_to(workdir, env.get(var)) for var in ("USERPROFILE", "LOCALAPPDATA")):
        raise UpdateInstallError(
            "The temporary folder is not inside your user profile, so the update was not saved."
        )


# --- Prepare ----------------------------------------------------------------------------------


async def fetch_verified_manifest(
    client: httpx.AsyncClient,
    info: UpdateInfo,
    *,
    current_code: int,
    highest_seen_code: int,
    keys: Sequence[PublicKey] | None = None,
) -> UpdateManifest:
    pair = info.manifest_assets()
    if pair is None:
        raise NoSignedManifest("This release has no signed update manifest.")
    manifest_asset, sig_asset = pair
    try:
        manifest_bytes = await fetch_small(client, manifest_asset.download_url, MAX_MANIFEST_BYTES)
        sig_bytes = await fetch_small(client, sig_asset.download_url, MAX_SIGNATURE_BYTES)
    except UpdateDownloadError as exc:
        raise ManifestError(str(exc)) from exc
    return verify_manifest(
        manifest_bytes,
        sig_bytes.decode("utf-8", errors="replace"),
        release_tag=info.tag,
        current_code=current_code,
        highest_seen_code=highest_seen_code,
        keys=keys,
    )


StageFn = Callable[[Path, Path, Path, VersionTag], tuple[Path, Path]]


async def prepare_update(
    client: httpx.AsyncClient,
    info: UpdateInfo,
    installation: Installation,
    *,
    current_code: int,
    highest_seen_code: int,
    keys: Sequence[PublicKey] | None = None,
    stage_macos: StageFn | None = None,
) -> PreparedUpdate:
    """Verify the manifest, download and verify the installer, and stage it if needed.

    Raises `NoSignedManifest` (show the link quietly), `ManifestError` or `UpdateDownloadError`
    or `UpdateInstallError` (show a warning and the link).
    """
    if installation.method is Method.LINK:
        raise UpdateInstallError("This installation cannot be updated from inside the app.")
    manifest = await fetch_verified_manifest(
        client, info, current_code=current_code, highest_seen_code=highest_seen_code, keys=keys
    )
    entry = choose_asset(manifest, installation)
    if entry is None:
        raise UpdateInstallError("This release has no installer for this system.")
    asset = info.named_asset(entry.name)
    if asset is None:
        raise UpdateInstallError("The release is missing the installer its manifest lists.")
    if installation.kind in (InstallKind.LINUX_DEB, InstallKind.LINUX_RPM):
        workdir = make_private_dir(handoff_parent(), prefix=HANDOFF_DIR_PREFIX)
    else:
        workdir = make_private_dir()
    try:
        check_private_location(workdir, installation)
        path = await download_asset(client, asset.download_url, entry, workdir)
        staged_app: Path | None = None
        staging_dir: Path | None = None
        if installation.kind is InstallKind.MACOS_APP and installation.method is Method.AUTO:
            assert installation.root is not None
            stage = stage_macos or stage_macos_bundle
            staged_app, staging_dir = await asyncio.to_thread(
                stage, path, workdir, installation.root, manifest.version
            )
    except BaseException:
        remove_tree(workdir)
        raise
    return PreparedUpdate(
        manifest=manifest,
        installation=installation,
        workdir=workdir,
        file=path,
        staged_app=staged_app,
        staging_dir=staging_dir,
    )


def _read_plist(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            data = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        raise UpdateInstallError("Could not read the app's Info.plist.") from exc
    if not isinstance(data, dict):
        raise UpdateInstallError("The app's Info.plist is malformed.")
    return data


def stage_macos_bundle(
    dmg: Path,
    workdir: Path,
    bundle: Path,
    expected: VersionTag,
    *,
    run: Callable[..., Any] = subprocess.run,
) -> tuple[Path, Path]:
    """Mount the verified `.dmg`, check the app inside, copy it next to `bundle`.

    Returns `(staged_app, staging_dir)`. The staging dir is a fresh hidden `mkdtemp` in the same
    folder as `bundle`, so the later swap is a pair of renames on one volume.
    """
    mnt = workdir / "mnt"
    mnt.mkdir(mode=0o700)
    staging_dir: Path | None = None
    try:
        run(
            [_HDIUTIL, "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mnt),
             str(dmg)],
            check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
        )  # fmt: skip
        try:
            apps = [p for p in mnt.iterdir() if p.suffix == ".app" and not p.is_symlink()]
            if len(apps) != 1 or not apps[0].is_dir():
                raise UpdateInstallError("The disk image does not contain exactly one app.")
            new_info = _read_plist(apps[0] / "Contents" / "Info.plist")
            cur_info = _read_plist(bundle / "Contents" / "Info.plist")
            if new_info.get("CFBundleIdentifier") != cur_info.get("CFBundleIdentifier"):
                raise UpdateInstallError("The downloaded app is not SearchMob Desktop.")
            new_version = VersionTag.parse(str(new_info.get("CFBundleShortVersionString", "")))
            if new_version is None or new_version.to_version_code() != expected.to_version_code():
                raise UpdateInstallError("The downloaded app's version does not match.")
            staging_dir = Path(tempfile.mkdtemp(prefix=MACOS_STAGING_PREFIX, dir=bundle.parent))
            target = staging_dir / bundle.name
            run(
                [_DITTO, str(apps[0]), str(target)],
                check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=600,
            )  # fmt: skip
        finally:
            run(
                [_HDIUTIL, "detach", str(mnt), "-force"],
                check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
            )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        if staging_dir is not None:
            remove_tree(staging_dir)
        raise UpdateInstallError("Could not unpack the macOS update.") from exc
    except UpdateInstallError:
        if staging_dir is not None:
            remove_tree(staging_dir)
        raise
    return target, staging_dir


# --- Apply ------------------------------------------------------------------------------------

# Positional parameters: $1 pid, $2 new bundle, $3 current bundle, $4 download dir, $5 staging dir,
# $6 "1" to relaunch in the background, $7 the in-progress marker. Waits up to two minutes for
# SearchMob to exit (and gives up, installing nothing, if it does not), swaps with two renames
# (restoring on failure), cleans up, and relaunches whichever bundle is in place. `open -g` keeps
# an automatic relaunch from taking focus.
MACOS_HELPER_SCRIPT: Final = """\
pid="$1"; new="$2"; dst="$3"; work="$4"; staging="$5"; background="$6"; marker="$7"
n=0
while kill -0 "$pid" 2>/dev/null; do
  n=$((n+1))
  if [ "$n" -gt 600 ]; then rm -f -- "$marker"; exit 1; fi
  sleep 0.2
done
old="$staging/previous.app"
if mv -- "$dst" "$old"; then
  if mv -- "$new" "$dst"; then
    rm -rf -- "$staging"
  else
    mv -- "$old" "$dst"
  fi
fi
rm -rf -- "$work"
rm -f -- "$marker"
if [ "$background" = "1" ]; then
  /usr/bin/open -g "$dst"
else
  /usr/bin/open "$dst"
fi
"""


def macos_helper_command(
    pid: int,
    prepared: PreparedUpdate,
    *,
    background: bool = True,
    marker: Path | None = None,
) -> list[str]:
    inst = prepared.installation
    if prepared.staged_app is None or prepared.staging_dir is None or inst.root is None:
        raise UpdateInstallError("The macOS update was not staged.")
    return [
        _SH,
        "-c",
        MACOS_HELPER_SCRIPT,
        "searchmob-update",
        str(pid),
        str(prepared.staged_app),
        str(inst.root),
        str(prepared.workdir),
        str(prepared.staging_dir),
        "1" if background else "0",
        str(marker or update_marker_path()),
    ]


def _ps_literal(value: str) -> str:
    """A PowerShell single-quoted string literal (no expansion; quotes doubled)."""
    return "'" + value.replace("'", "''") + "'"


# Waits up to two minutes for this process and then for every other process running SearchMob's
# program file to exit; if any is still running it installs nothing and does not relaunch. Then a
# silent per-user `msiexec`; the download folder is removed only after a successful install, so
# install.log survives a failure. An automatic relaunch starts minimized so it does not take focus.
WINDOWS_HELPER_TEMPLATE: Final = """\
$ErrorActionPreference = 'SilentlyContinue'
$exe = {exe}
$marker = {marker}
Wait-Process -Id {pid} -Timeout 120
if (Get-Process -Id {pid}) {{ Remove-Item -LiteralPath $marker -Force; exit 1 }}
$others = @(Get-Process | Where-Object {{ $_.Path -eq $exe }})
if ($others.Count -gt 0) {{ $others | Wait-Process -Timeout 120 }}
if (@(Get-Process | Where-Object {{ $_.Path -eq $exe }}).Count -gt 0) {{
  Remove-Item -LiteralPath $marker -Force
  exit 1
}}
$msiexec = Join-Path $env:SystemRoot 'System32\\msiexec.exe'
$proc = Start-Process -FilePath $msiexec -ArgumentList {msi_args} -Wait -PassThru
if ($proc -and ($proc.ExitCode -eq 0 -or $proc.ExitCode -eq 3010)) {{
  Remove-Item -LiteralPath {work} -Recurse -Force
}}
Remove-Item -LiteralPath $marker -Force
Start-Process -FilePath $exe{window_style}
"""


def windows_helper_script(
    pid: int,
    prepared: PreparedUpdate,
    *,
    background: bool = True,
    marker: Path | None = None,
) -> str:
    inst = prepared.installation
    if inst.executable is None:
        raise UpdateInstallError("Could not find SearchMob's program file to restart it.")
    msi, log = str(prepared.file), str(prepared.workdir / INSTALL_LOG_NAME)
    # A double quote cannot appear in a Windows path; refuse rather than mis-quote if it does.
    if '"' in msi or '"' in log:
        raise UpdateInstallError("The update path is not safe to pass to the installer.")
    msi_args = f'/i "{msi}" /qn /norestart ALLUSERS=2 MSIINSTALLPERUSER=1 /l*v "{log}"'
    return WINDOWS_HELPER_TEMPLATE.format(
        pid=int(pid),
        msi_args=_ps_literal(msi_args),
        work=_ps_literal(str(prepared.workdir)),
        exe=_ps_literal(str(inst.executable)),
        marker=_ps_literal(str(marker or update_marker_path())),
        window_style=" -WindowStyle Minimized" if background else "",
    )


def windows_helper_command(
    pid: int,
    prepared: PreparedUpdate,
    *,
    system_root: str | None = None,
    background: bool = True,
    marker: Path | None = None,
) -> list[str]:
    root = system_root or os.environ.get("SystemRoot") or r"C:\Windows"
    powershell = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    script = windows_helper_script(pid, prepared, background=background, marker=marker)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    return [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-EncodedCommand",
        encoded,
    ]


def check_prepared(prepared: PreparedUpdate) -> None:
    """Refuse a prepared update whose files were swapped for symlinks or something else since
    they were verified. Raises `UpdateInstallError`."""

    def _real(path: Path, *, directory: bool) -> bool:
        try:
            info = path.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode):
            return False
        return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)

    if not _real(prepared.workdir, directory=True) or not _real(prepared.file, directory=False):
        raise UpdateInstallError("The downloaded update changed on disk; discarding it.")
    if prepared.file.parent != prepared.workdir:
        raise UpdateInstallError("The downloaded update is not where it was saved.")
    if prepared.staged_app is not None and not _real(prepared.staged_app, directory=True):
        raise UpdateInstallError("The staged update changed on disk; discarding it.")


def _holds_recent_log(path: Path, now: float) -> bool:
    try:
        return now - (path / INSTALL_LOG_NAME).lstat().st_mtime < FAILED_LOG_KEEP_S
    except OSError:
        return False


def cleanup_leftovers(installation: Installation, *, now: float | None = None) -> int:
    """Remove stale download, hand-off and (macOS) staging folders. Never raises.

    A download folder that still holds a recent failed install's log is kept, so the failure can be
    reported and looked into; it goes once the log is a week old.
    """
    removed = 0
    when = time.time() if now is None else now
    with contextlib.suppress(Exception):
        temp = Path(tempfile.gettempdir())
        with contextlib.suppress(OSError):
            for entry in temp.iterdir():
                if entry.name.startswith(PRIVATE_DIR_PREFIX) and _holds_recent_log(entry, when):
                    with contextlib.suppress(OSError):
                        os.utime(entry, None)  # look fresh to the sweep below
        removed += remove_leftovers([temp], now=when)
        if installation.kind in (InstallKind.LINUX_DEB, InstallKind.LINUX_RPM):
            removed += remove_leftovers(
                [handoff_parent()],
                prefixes=(HANDOFF_DIR_PREFIX,),
                max_age_s=HANDOFF_KEEP_S,
                now=when,
            )
        if installation.kind is InstallKind.MACOS_APP and installation.root is not None:
            removed += remove_leftovers(
                [installation.root.parent], prefixes=(MACOS_STAGING_PREFIX,), now=when
            )
    return removed


def find_install_log(parent: Path | None = None) -> Path | None:
    """The newest install.log a failed Windows install left in a download folder, if any."""
    root = parent or Path(tempfile.gettempdir())
    logs: list[tuple[float, Path]] = []
    with contextlib.suppress(OSError):
        for entry in root.iterdir():
            if not entry.name.startswith(PRIVATE_DIR_PREFIX) or entry.is_symlink():
                continue
            log = entry / INSTALL_LOG_NAME
            with contextlib.suppress(OSError):
                info = log.lstat()
                if stat.S_ISREG(info.st_mode):
                    logs.append((info.st_mtime, log))
    return max(logs)[1] if logs else None


# --- In-progress marker -----------------------------------------------------------------------


def update_marker_path() -> Path:
    """Where the running helper's process id is recorded while it installs."""
    return Path(platformdirs.user_config_dir("SearchMob", "FlintWave")) / "update-in-progress.json"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def write_update_marker(helper_pid: int, path: Path | None = None) -> None:
    """Record the helper's process id. Best effort: a missing marker only loses the guard."""
    target = path or update_marker_path()
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": int(helper_pid), "started": time.time()}), "utf-8")
        os.replace(tmp, target)


def update_in_progress(
    path: Path | None = None,
    *,
    now: float | None = None,
    pid_alive: Callable[[int], bool] = _pid_alive,
) -> bool:
    """True while an update helper is installing. A stale or unreadable marker is removed.

    Stale means the helper process is gone or the marker is older than `MARKER_MAX_AGE_S`, so a
    crashed helper never keeps SearchMob from starting for long.
    """
    target = path or update_marker_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        pid, started = int(data["pid"]), float(data["started"])
    except FileNotFoundError:
        return False
    except (OSError, ValueError, TypeError, KeyError):
        pid, started = 0, 0.0
    when = time.time() if now is None else now
    if 0 <= when - started < MARKER_MAX_AGE_S and pid_alive(pid):
        return True
    with contextlib.suppress(OSError):
        target.unlink()
    return False


def apply_update(
    prepared: PreparedUpdate,
    *,
    pid: int | None = None,
    popen: Callable[..., Any] = subprocess.Popen,
    background: bool = True,
    marker: Path | None = None,
) -> None:
    """Start the detached helper that installs `prepared` once this process exits.

    `background` relaunches without taking focus (an automatic restart). The caller must quit the
    app promptly after this returns. Raises `UpdateInstallError` when the update cannot be applied
    automatically.
    """
    inst = prepared.installation
    if inst.method is not Method.AUTO:
        raise UpdateInstallError("This installation cannot be updated automatically.")
    check_prepared(prepared)
    my_pid = os.getpid() if pid is None else pid
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if inst.kind is InstallKind.MACOS_APP:
        argv = macos_helper_command(my_pid, prepared, background=background, marker=marker)
        kwargs["start_new_session"] = True
    elif inst.kind is InstallKind.WINDOWS_USER:
        argv = windows_helper_command(my_pid, prepared, background=background, marker=marker)
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        raise UpdateInstallError("This installation cannot be updated automatically.")
    try:
        helper = popen(argv, **kwargs)
    except OSError as exc:
        raise UpdateInstallError("Could not start the installer.") from exc
    helper_pid = getattr(helper, "pid", None)
    if isinstance(helper_pid, int):
        write_update_marker(helper_pid, marker)


# --- Idle and bookkeeping ---------------------------------------------------------------------


def is_idle(
    *,
    busy_ops: int,
    served_in_flight: int,
    modal_open: bool,
    ms_since_input: int,
    require_quiet: bool = True,
    quiet_ms: int = IDLE_QUIET_MS,
    window_in_use: bool = False,
    served_busy_ms: int = 0,
) -> bool:
    """True when restarting now would interrupt nothing.

    Nothing running in the window (`busy_ops`: searches, AI answers, update work), nothing being
    served to a browser (for at most `SERVED_POSTPONE_CAP_MS` in a row), and no dialog open. An
    automatic restart (`require_quiet`) also needs no input for `quiet_ms` and the window hidden,
    minimized or in the background; Restart now skips those two.
    """
    if busy_ops > 0 or modal_open:
        return False
    if served_in_flight > 0 and served_busy_ms < SERVED_POSTPONE_CAP_MS:
        return False
    if not require_quiet:
        return True
    return not window_in_use and ms_since_input >= quiet_ms


def _code(version: str) -> int:
    parsed = VersionTag.parse(version) if version else None
    return parsed.to_version_code() if parsed is not None else 0


def reconcile_attempt(prefs: UserPreferences, current_code: int) -> UserPreferences:
    """Fold the result of an install attempt into prefs at startup.

    If SearchMob tried to install a version and is still older than it, that version is recorded as
    failed so it is not installed automatically again (no restart loop). A failed record that the
    running version has caught up with is cleared.
    """
    attempted = str(prefs.update_attempted_version or "")
    failed = str(prefs.update_failed_version or "")
    if attempted:
        if _code(attempted) > current_code:
            failed = attempted
        attempted = ""
    if failed and _code(failed) <= current_code:
        failed = ""
    if attempted == prefs.update_attempted_version and failed == prefs.update_failed_version:
        return prefs
    return replace(prefs, update_attempted_version=attempted, update_failed_version=failed)


def auto_install_blocked(prefs: UserPreferences, version: VersionTag) -> bool:
    return (
        bool(prefs.update_failed_version)
        and _code(prefs.update_failed_version) == version.to_version_code()
    )
