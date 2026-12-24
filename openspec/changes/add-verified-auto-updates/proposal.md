## Why

The update path today proves integrity but not origin. Clicking Update downloads the macOS `.dmg`
or Windows `.msi` and checks it against `SHA256SUMS`, but that file comes from the same GitHub
release as the installer. Anyone who can change the release (a leaked token, a compromised
workflow step, a mistaken upload) can change both, and the app would install whatever they
uploaded. For an app whose whole point is keeping the owner's searches private, the updater is the
one place that can run new code on the machine, so it must only ever run code the maintainer
signed.

It is also not automatic. Every platform ends at a manual installer or the release page, and the
newest release (v26.11.02) has no assets at all because its release run failed, so right now every
user is sent to an empty page. The owner wants updates to install themselves, asking only when the
system genuinely cannot update itself.

## What Changes

- Every release carries `update-manifest.json` (app id, version, tag, and per-asset name, size,
  SHA-256) plus `update-manifest.json.minisig`, an Ed25519 signature in minisign format made in a
  separate, approval-gated CI job. Public keys (a main key and a backup for rotation) are compiled
  into the app.
- The app refuses an update on any mismatch: bad or unknown-key signature, manifest version not
  equal to the release tag, not strictly newer than the running version, older than the highest
  version it has seen before (stored in prefs), asset too large, wrong size, or wrong SHA-256.
  Downloads are HTTPS-only to GitHub hosts and land in a private `mkdtemp` directory.
- Installs become automatic where the platform allows it without extra rights:
  - Windows per-user MSI installs: silent `msiexec` after SearchMob exits, then relaunch.
  - macOS: replace the `.app` bundle in place when its folder is writable and the app is not
    translocated or running from a disk image, then relaunch.
  The restart happens only when SearchMob is idle (no search in the window or on the served page,
  no AI answer streaming, no dialog open, no input for two minutes).
- Where the system cannot update itself (Linux `.deb`/`.rpm` need administrator rights, Windows
  per-machine installs, Flatpak, pip/source installs) the app keeps the banner. For `.deb`, `.rpm`
  and per-machine MSI, Update downloads and verifies the package and hands it to the system
  installer; Flatpak and source installs open the release page.
- A new "Install updates automatically" switch (on by default) sits under the existing "Check for
  updates" switch. The daily check, the strictly-newer rule, no prereleases, and Check Now stay.
- The check and downloads use a dedicated client with a fixed generic User-Agent, no cookies, no
  identifiers, and no environment proxies.
- The release workflow is fixed so releases are not published empty, and gains the manifest and
  signing jobs. `SHA256SUMS` and the installer file names stay, so older clients keep working.
- `tools/update_signing.py` lets the owner create the two keypairs locally, outside the repo.

## Capabilities

### New Capabilities
- `verified-auto-update`: verify signed release manifests and install updates automatically when
  idle where the platform allows it, falling back to a hand-off or the release page.
- `signed-release-pipeline`: build, describe, sign and publish release assets so that every release
  carries a verifiable manifest and is never published without its installers.

### Modified Capabilities
<!-- None archived yet; the existing update check behaviour is restated in verified-auto-update. -->

## Non-goals

- Code signing or notarization of the installers themselves (still on the roadmap; needs paid
  certificates). The manifest signature is what the updater trusts.
- Auto-updating the Flatpak from inside its sandbox. Flatpak users update through their software
  centre or the release page.
- Running anything as root or prompting for administrator rights from the app. System packages are
  handed to the system installer, which asks for the password itself.
- Delta updates, update channels, or offering prereleases.
- Generating the real signing keys. The owner creates them; the repo ships a marked placeholder.
- Android: the Android app has its own install path; nothing here changes it.

## Impact

- Network: no new hosts. The daily GET to `api.github.com` stays; when an update exists the app
  also downloads two small manifest files and one installer from GitHub release asset hosts.
- Stored data (non-secret, `prefs.json`): `update_auto_install`, `update_highest_seen_code`,
  `update_attempted_version`, `update_failed_version`.
- Dependencies: none new at runtime (`cryptography` already ships Ed25519; BLAKE2b is in the
  standard library). The signing job installs hash-pinned `cryptography` from PyPI.
- New modules: `minisign.py`, `update_keys.py`, `update_manifest.py`, `update_install.py`,
  `server/activity.py`. Modified: `update.py`, `update_download.py`, `prefs.py`, the main window,
  the settings dialog, the CLI update check, `release.yml`, `pyproject.toml`, `SECURITY.md`.
- CI: a `release` GitHub environment with a required reviewer and the `UPDATE_SIGNING_KEY` and
  `UPDATE_SIGNING_KEY_PASSWORD` secrets.
