## ADDED Requirements

### Requirement: Throttled, opt-out update check

The system SHALL check GitHub for the latest release at most about once a day while the update
check is enabled (default on), SHALL offer only a release whose version is strictly newer than the
running version, SHALL never offer a draft or prerelease, and SHALL provide a Check Now action. When
the check is turned off the system SHALL make no update request at all.

#### Scenario: Check disabled

- **WHEN** the owner has turned off "Check for updates on launch"
- **THEN** no request is sent to GitHub and no update is downloaded or installed

#### Scenario: Same or older release

- **WHEN** the latest release version is equal to or older than the running version
- **THEN** no update is offered

### Requirement: Private update requests

Update requests SHALL be plain HTTPS GETs with a fixed generic User-Agent, no cookies, no
environment proxies, and no user, device, or install identifier. Every request, including each
redirect hop, SHALL be refused unless it is HTTPS to `api.github.com`, `github.com`, or a
`githubusercontent.com` asset host.

#### Scenario: Redirect to plain HTTP

- **WHEN** a download redirects to an `http://` URL
- **THEN** the request is refused and nothing is installed

### Requirement: Signed manifest verification

The system SHALL install an update only after verifying the release's `update-manifest.json`
against `update-manifest.json.minisig` with a compiled-in Ed25519 public key (minisign prehashed
format, file signature and trusted-comment signature both valid). The manifest SHALL name this app,
its tag SHALL equal the release tag, and its version SHALL equal that tag without the `v` prefix.

#### Scenario: Bad signature

- **WHEN** the manifest or its signature has been altered
- **THEN** the update is refused and the owner is offered the release page

#### Scenario: Unknown key

- **WHEN** the manifest is validly signed by a key that is not compiled into the app
- **THEN** the update is refused

#### Scenario: Manifest for another tag

- **WHEN** a validly signed manifest names a tag or version different from the release it was
  attached to
- **THEN** the update is refused

#### Scenario: Release without a manifest

- **WHEN** the latest release has no manifest or no signature
- **THEN** nothing is downloaded or installed and the banner links to the release page

### Requirement: Rollback protection

The system SHALL refuse a manifest whose version is not strictly newer than the running version or
is older than the highest manifest version previously accepted, which SHALL be stored in the
preferences.

#### Scenario: Older signed manifest replayed

- **WHEN** the app has accepted a manifest for 26.12.02 and later sees a validly signed manifest
  for 26.12.01, which is still newer than the running 26.11.02
- **THEN** the update is refused

### Requirement: Verified, private download

The system SHALL download the selected asset over HTTPS into a newly created private temporary
directory, SHALL stop once the body exceeds the manifest size or a hard cap of 512 MiB, and SHALL
use the file only if its size and SHA-256 equal the manifest entry. On any failure the directory
SHALL be deleted.

#### Scenario: Hash mismatch

- **WHEN** the downloaded bytes do not match the manifest SHA-256
- **THEN** the file is deleted and nothing is installed

#### Scenario: Oversized body

- **WHEN** the server sends more bytes than the manifest size
- **THEN** the download stops, the file is deleted, and nothing is installed

### Requirement: Automatic install where the system allows it

When "Install updates automatically" is on (default off until releases are built from the
hash-locked dependency files), the system SHALL download, verify and
install updates without asking where the running copy can be replaced with the user's own rights:
a per-user Windows MSI install, and a macOS app bundle in a writable folder that is not translocated
or on a disk image.

#### Scenario: Auto install turned off

- **WHEN** "Install updates automatically" is off and an update is found
- **THEN** only the banner and notification appear; nothing is downloaded until the owner clicks
  Update

#### Scenario: Per-user Windows install

- **WHEN** a verified update is staged on a per-user Windows install and the app is idle
- **THEN** the app quits, the MSI installs silently, and the app starts again

#### Scenario: Switched off while an update waits

- **WHEN** an update is staged and the owner turns off update checks or automatic installs
- **THEN** the staged files are deleted and the app does not restart for it

#### Scenario: App still running when the helper gives up

- **WHEN** the Windows helper has waited two minutes and a copy of SearchMob is still running
- **THEN** it installs nothing and does not relaunch

### Requirement: One copy at a time

The GUI SHALL hold a single-instance lock and SHALL refuse to start while an update helper is
installing. A lock or marker left by a crashed process SHALL be treated as stale.

#### Scenario: Started during an install

- **WHEN** SearchMob is started while the helper is installing an update
- **THEN** it says an update is being installed and exits

#### Scenario: After a crash

- **WHEN** SearchMob crashed and left its lock file behind
- **THEN** the next start succeeds

### Requirement: Quitting is never held up by a download

Quitting SHALL cancel a background update download and delete its partial file, so the process
exits promptly.

#### Scenario: Quit mid-download

- **WHEN** the owner quits while an update is downloading
- **THEN** the app exits within seconds and no partial download is left behind

### Requirement: Fallback where the system cannot update itself

Where the system cannot update itself, the system SHALL keep the update banner. For Linux
`.deb`/`.rpm` and per-machine Windows installs, Update SHALL download and verify the package and
hand it to the system installer. For Flatpak and source installs, Update SHALL open the release
page. The app SHALL never run anything with elevated rights itself.

#### Scenario: Flatpak

- **WHEN** the app runs as a Flatpak and an update is found
- **THEN** the banner links to the release page and nothing is downloaded

#### Scenario: Debian package

- **WHEN** the app was installed from the `.deb` and the owner clicks Update
- **THEN** the verified `.deb` is saved in a private folder under the owner's Downloads folder (not
  /tmp) and opened in the system's software installer

### Requirement: Restart only when idle

The system SHALL restart for a staged update only when no work is running in the window or being
served to a browser (served requests hold it off for at most 30 minutes), no dialog is open, there
has been no input for ten minutes, and the window is hidden, minimized or inactive. An automatic
relaunch SHALL NOT take focus. "Restart now" SHALL skip the quiet period and the window rule.

#### Scenario: Search in progress

- **WHEN** an update is staged while a search is running
- **THEN** the app does not restart until the search has finished and the other idle conditions
  hold

#### Scenario: Window in use

- **WHEN** an update is staged and the window is open and active
- **THEN** the app does not restart automatically

### Requirement: Failed installs fall back to the link

If the app starts again on an older version than the one it tried to install, or the installer
cannot be started, the system SHALL stop installing that version automatically and offer the
release page instead. After an automatic attempt it SHALL only update the banner, with no dialog
and no browser window.

#### Scenario: Installer cannot start on a timer tick

- **WHEN** starting the install helper fails during an automatic restart
- **THEN** the version is recorded as failed, the banner offers the download, and no dialog or
  browser window opens

#### Scenario: Failed install does not loop

- **WHEN** the app restarts after an install attempt and still runs the old version
- **THEN** it does not try to install that version again automatically
