# Design: verified-auto-update

## Trust model

The release on GitHub is untrusted storage. The only thing the app trusts is an Ed25519 signature
made with a key the owner holds, checked against public keys compiled into the build the user is
already running. A compromised release, token, or non-signing workflow job can at worst withhold an
update; it cannot make the app install anything.

Two public keys are compiled in (`update_keys.py`): `main` signs every release, `backup` is kept
offline for rotation. A signature from either is accepted. To rotate, ship a release signed by the
current key whose key list adds the new key, then retire the old one in a later release.

## Manifest

`update-manifest.json`, written by CI after all installers are staged and renamed:

```json
{
  "schema": 1,
  "app": "searchmob-desktop",
  "version": "26.12.01",
  "tag": "v26.12.01",
  "assets": [
    {"name": "SearchMob.Desktop-26.12.01.msi", "size": 61234567, "sha256": "<64 hex>"}
  ]
}
```

`update-manifest.json.minisig` is a standard minisign signature of the exact manifest bytes:

```
untrusted comment: signature from SearchMob Desktop release key
base64("ED" || key_id[8] || ed25519(BLAKE2b-512(manifest))[64])
trusted comment: searchmob-desktop v26.12.01
base64(ed25519(signature[64] || trusted_comment_bytes))
```

Only the prehashed `ED` form is accepted (the spec says new verifiers should not accept legacy
`Ed` by default). Both the file signature and the global signature over the trusted comment must
verify, with the key whose `key_id` matches. Public keys use the minisign format
`base64("Ed" || key_id || pk)`. The verifier is `cryptography`'s `Ed25519PublicKey` plus
`hashlib.blake2b`, so there is no new runtime dependency. Signatures made with the reference
`minisign` tool verify too, so the owner can sign by hand in an emergency.

## Acceptance rules (all must hold, else no install)

1. The latest release JSON parses, is not a draft or prerelease, and its tag is a plain `vYY.MM.VV`.
2. It has both `update-manifest.json` and `update-manifest.json.minisig` assets. If either is
   missing the app shows the link and does not install (this covers every release made before this
   change).
3. Both files download over HTTPS from an allowed GitHub host and are under 64 KiB / 4 KiB.
4. The signature verifies with a compiled-in key (any non-placeholder key).
5. The manifest JSON is schema 1, `app == "searchmob-desktop"`, `tag` equals the release tag, and
   `version` equals the tag without its `v`.
6. The version is strictly newer than the running version and not older than
   `update_highest_seen_code` (rollback protection against an older, validly signed manifest).
   After a manifest passes, its version code is stored as the new highest seen.
7. The asset chosen for this install has a safe name (`[A-Za-z0-9._-]`, no leading dot), a size
   between 1 byte and 512 MiB, and a 64-hex SHA-256.
8. The download is streamed into a private `tempfile.mkdtemp()` directory (0700 on POSIX, random
   name), stops as soon as it exceeds the manifest size, and must match the size and SHA-256
   exactly. Anything else deletes the directory.

## Network and privacy

`make_update_client()` builds a dedicated `httpx.AsyncClient`: fixed `User-Agent:
SearchMob-Desktop` (no version, no OS, no install id), no cookies, `trust_env=False`, and a request
hook that rejects any request (including redirect hops) that is not `https://` to exactly
`api.github.com`, `github.com`, `release-assets.githubusercontent.com` (where release downloads
redirect today) or `objects.githubusercontent.com` (the older asset host). No wildcard: other
`githubusercontent.com` hosts serve user content (raw files, gists). It replaces the rotating browser UA the
check used to borrow from the search proxy: a browser disguise is meant to blend searches in with
browser traffic and is pointless for a GitHub API call, and a fixed string is the less
fingerprintable choice. No query string, header, or body carries anything about the user.

## Install methods

`detect_install()` looks at how the running copy was installed. A Briefcase bundle keeps the
package at `<root>/app/searchmob_desktop`, which separates packaged installs from pip or source.

| Install | Detection | Method |
| --- | --- | --- |
| macOS `.app` | bundle ancestor of the package, owned by the user, parent writable, not under `/Volumes/` or `AppTranslocation` | automatic: mount the `.dmg` read-only into the private dir, check the bundle id and version in `Info.plist`, `ditto` it into a hidden staging dir next to the bundle, then after exit swap with two renames and relaunch with `open` |
| macOS other | bundle not writable, translocated, or on a disk image | hand-off: open the verified `.dmg` |
| Windows per-user | install root under `%LOCALAPPDATA%` | automatic: after exit (`Wait-Process -Id <pid> -Timeout 120`, then every other process running the app's exe; if any is still running, install nothing and do not relaunch), `msiexec /i <msi> /qn /norestart ALLUSERS=2 MSIINSTALLPERUSER=1 /l*v install.log`, then relaunch (minimized after an automatic restart) |
| Windows per-machine | any other root | hand-off: open the verified `.msi` (Windows asks for consent) |
| Linux `.deb` / `.rpm` | Briefcase root under `/usr`, `/usr/bin/dpkg-query -S` or `/usr/bin/rpm -qf` owns it | hand-off: verify into `~/Downloads/SearchMob-update-XXXX/` (mode 0700; home if there is no Downloads folder) and open it with `xdg-open` (the software centre asks for the password). Not /tmp: the snap App Center cannot read it. Removed at a start a day later |
| Flatpak | `FLATPAK_ID` or `/.flatpak-info` | link only |
| pip / source | not a Briefcase layout | link only |

Helpers run detached after SearchMob quits, because Windows locks running files and macOS should
not have its bundle replaced under it. Arguments are never built into a shell string: the macOS
helper is a fixed `/bin/sh -c` script that takes its paths as positional parameters, and the
Windows helper is a fixed PowerShell script whose paths are inserted as single-quoted literals
(single quotes doubled) and passed with `-EncodedCommand`, run by absolute path. Tools are called
by absolute path (`/usr/bin/hdiutil`, `/usr/bin/ditto`, `/usr/bin/open`, `/usr/bin/dpkg-query`,
`/usr/bin/rpm`, `%SystemRoot%` paths). On Windows the private download folder must be inside
`%USERPROFILE%` or `%LOCALAPPDATA%` (mkdtemp cannot set ACLs; the profile's inherited ones keep
other accounts out), else the update is refused.

While a helper runs it is recorded in `update-in-progress.json` (helper pid and start time) in the
config folder, and the helper deletes it before relaunching. A starting copy of SearchMob that
finds a live, recent marker says an update is being installed and exits. The GUI also holds a
`QLockFile` single-instance lock, so a second copy cannot start mid-update. Neither can strand the
user after a crash: QLockFile treats a lock whose process is gone as stale (`setStaleLockTime(0)`
means "stale only when the owner is dead"), and a marker is stale when its pid is gone or it is
older than 15 minutes.

After a failed MSI install the download folder, with `install.log`, is kept for a week (the
leftover sweep skips folders holding a recent log) and its path is shown in the status bar at the
next start, so the failure can be looked into.

## Idle-only restart

`is_idle()` is a pure function used by a 15 second timer once an update is staged. SearchMob is
idle when all of these hold:

- no search running in the window (`_busy_ops` counts searches, AI answers, and update work);
- no search being served to a browser (`server/activity.py` counts in-flight `/search`,
  `/api/search`, `/suggest` and `/img` requests), for at most 30 minutes in a row: in LAN mode other
  devices could otherwise postpone the restart forever;
- no modal dialog open (Settings, wizard, message boxes);
- for an automatic restart: no keyboard or mouse input in the app for ten minutes, and the window
  is hidden (tray), minimized, or not the active window.

The relaunch never takes focus after an automatic restart (`open -g` on macOS, a minimized window
on Windows). Clicking "Restart now" skips the quiet period and the window rule and relaunches
normally.

On every tick, unless the user clicked "Restart now", the timer re-reads the preferences and drops
the staged update (deleting its files) if update checks or automatic installs were turned off. The
Settings switches also stop the timer straight away.

Before quitting, the app records `update_attempted_version`. On the next start, if the running
version is still older, the attempt is recorded in `update_failed_version` and that version is no
longer installed automatically (the banner offers the link instead), so a broken installer cannot
cause a restart loop. A newer release clears it. If starting the helper fails on a timer tick, the
version is recorded as failed at once; because nobody asked for that restart, the app only changes
the banner ("could not be installed automatically", with a Download button): no dialog and no
browser window. A failure after "Restart now" explains itself and opens the release page.

## Quitting during a download

Update work runs as an `AsyncWorker` on the global thread pool. Qt waits for pool threads when the
app exits, so a download left running would keep the process alive until it finished. The worker
can be cancelled from any thread (it cancels its asyncio task with `call_soon_threadsafe`);
`aboutToQuit` and the window's real close cancel the prepare, `prepare_update` removes the partial
file and its folder as the cancellation unwinds, and the process exits at once.

## Release workflow

Jobs, in order, on a `v*` tag push only (the extra `release: published` trigger is dropped; it made
every tag run twice and let a hand-made release sit empty while builds ran):

1. `version` (no environment, `contents: read`, `actions: read`): `tools/release_checks.py
   version` checks the tag (without `v` and any `-rc` suffix) equals `version.py` and the
   `[tool.briefcase]` version and is within a month of today, and git checks the tagged commit is
   on main. `tools/release_checks.py controls` then fails unless the release controls are in
   place: `${{ secrets.UPDATE_SIGNING_KEY != '' }}` is false in this job (it has no environment,
   so true would mean a repository or organization secret); `GET
   /repos/{repo}/environments/release` shows a `required_reviewers` rule with reviewers and a
   custom deployment policy whose entries are all `v*` tag patterns; and an active tag ruleset
   restricts creation, update and deletion of `v*` tags. The environment endpoints need the
   `actions: read` permission and are readable by anyone on a public repository; rulesets need
   only read access. The token cannot see ruleset bypass actors, so that stays a manual check.
2. `build`: see "Hash-locked builds". `--no-input` everywhere and `--adhoc-sign` on Linux
   (Briefcase 0.4.7 added a GPG prompt for system packages, which aborted the deb and rpm legs).
   No pip cache.
3. `manifest` (no secrets, `contents: read`): stage and rename assets (two assets that would get
   the same name fail the job), write `SHA256SUMS` (every asset, the Flatpak included) and
   `update-manifest.json` (exactly one `.dmg`, `.msi`, `.deb` and `.rpm`; the Flatpak is link-only
   and not built from the locks, so it is left out), upload them as artifacts.
4. `sign` (environment `release`, `contents: read`, only first-party `actions/*` steps): installs
   hash-pinned `cryptography`, checks the manifest describes exactly this tag (tag, version, app,
   one installer of each kind, sanitized unique names), then signs it with `UPDATE_SIGNING_KEY`
   (and `UPDATE_SIGNING_KEY_PASSWORD`). The secrets are set only in the env of the signing step;
   the script reads them from the environment, never echoes them, and writes the key nowhere.
5. `publish` (`contents: write`): verifies the signature with the app's own verifier and the
   compiled-in keys (so a release the app cannot verify is never published), checks every
   installer against its size and SHA-256 in the manifest, then publishes every file, including
   `SHA256SUMS`, in one `softprops/action-gh-release` step.

`-rc` tags run the same jobs, signing included, so the pipeline can be tested, and publish a
pre-release. Clients ignore them twice over: they read only `/releases/latest`, and the manifest
parser refuses a tag with a suffix. That is simpler than a second code path that skips signing.

Manifests have no expiry. Rollback protection stops replaying an old manifest as an upgrade, but a
network attacker who could also break HTTPS to GitHub could hide new releases (a freeze attack).
An expiry field would need clock trust and re-signing old releases; it is left out on purpose.

## Hash-locked builds

The installers the app updates itself from must not depend on what PyPI serves at tag time. So:

- `requirements/build-tools.txt`: pip and Briefcase 0.4.7 with their own dependencies, hashed,
  installed with `pip install --require-hashes --no-deps --only-binary :all:`. The project itself
  is not pip-installed on the build runners.
- `requirements/bundle/<target>.txt` for `macos`, `windows`, `ubuntu-24.04` and `fedora-44`: the
  app's runtime closure (`[project].dependencies`, the app's Briefcase `requires` and the
  per-platform ones), resolved with `uv pip compile --generate-hashes --only-binary :all:` for that
  target's Python and platform, constrained by `requirements.lock`. macOS is resolved for the
  bundle's minimum macOS (13.0), which is why it gets PySide6 6.11.3 (6.12 wheels need macOS 14).
- The build downloads that closure with `pip download --require-hashes --no-deps --only-binary
  :all:` for the target (both architectures on macOS, for Briefcase's universal build) into an
  empty wheelhouse under `BRIEFCASE_HOME`, and runs Briefcase with
  `-C requirement_installer_args=['--no-index', '--find-links=<wheelhouse>']`. Briefcase's pip can
  then install only hash-checked files. On Linux the wheelhouse is under Briefcase's data folder,
  which it mounts into the Docker build at `/briefcase`.
- Docker base images are pinned by digest: `ubuntu:24.04@sha256:541f4bc6...` and
  `fedora:44@sha256:15da97ed...` (Fedora 41 reached end of life).
- `tools/lock_bundle.py` regenerates the locks; a test checks every requirement is locked with
  hashes, no lock line has an environment marker, and the locks agree with `requirements.lock`.

Not covered by the locks: Briefcase's own downloads (templates pinned by commit and support
packages and WiX by hash inside Briefcase 0.4.7), the distribution packages installed inside the
Docker images (signed by the distributions, not pinned), and the Flatpak, which flatpak-builder
builds inside its sandbox from the freedesktop 25.08 runtime (23.08 reached end of life; Briefcase
0.4.7's own templates default to 25.08). The Flatpak is never installed by the app, so it stays out
of the signed manifest.

**Automatic installs are blocked on this.** `update_auto_install` defaults to off. Turning the
default on is not follow-up work to do at leisure: it waits until a release has been built through
the locked pipeline above and installed by hand on macOS and Windows (owner step 8).

## Transition

- Old clients read `SHA256SUMS` and the `.dmg`/`.msi` by suffix. Both stay, with the same names.
- New clients that meet a release without a manifest show the link and never install it.
- Until the owner pastes real public keys, the compiled-in keys are placeholders: the verifier
  rejects everything, so the app shows the link, and the `publish` job fails closed.

## Owner steps

All of these are required before the first signed release.

1. Create the keys on a trusted machine, in a private local folder:
   `python tools/update_signing.py keygen --out ~/searchmob-update-keys` (needs `cryptography`,
   for example from the project's dev venv). The tool refuses this repository, any git work tree,
   and folders that look synced (Dropbox, OneDrive, iCloud, Nextcloud, Syncthing and similar). It
   asks for two different passwords (main and backup: the main one is stored as a release secret,
   and the backup must survive that secret leaking), writes `main.key`, `main.pub`, `backup.key`,
   `backup.pub` with owner-only permissions, and prints the two public keys and the `gh secret set`
   commands. Keep `backup.key` and its password offline, apart from each other. If you make keys with the minisign program instead, minisign 2 needs `-G -E`
   (Ed25519); its default SLH-DSA keys are refused.
2. Create the `release` environment: Settings, Environments, New environment `release`, enable
   "Required reviewers" and add yourself, and under "Deployment branches and tags" allow only
   tags matching `v*`. Both settings are mandatory: without them any workflow run could reach the
   key.
3. Add a tag ruleset (Settings, Rules, Rulesets, New tag ruleset) targeting `v*` that restricts
   creation, update and deletion, with only yourself in the bypass list. Without it anyone with
   write access could push a `v*` tag and request a signature.
4. Add the secrets to that environment, never as repository secrets (a repository secret is
   readable by every workflow job; an environment secret only by jobs in `release`):
   `gh secret set UPDATE_SIGNING_KEY --env release -R FlintWave/SearchMob-Desktop < main.key` and
   `gh secret set UPDATE_SIGNING_KEY_PASSWORD --env release -R FlintWave/SearchMob-Desktop`
   (it prompts for the value). Check with `gh secret list -R FlintWave/SearchMob-Desktop` that
   neither name appears as a repository secret.
5. Paste the two printed public keys into `src/searchmob_desktop/update_keys.py`, replacing the
   placeholders, and merge that before tagging the next release.
6. Bump `src/searchmob_desktop/version.py` and `[tool.briefcase] version` in `pyproject.toml` to
   the new version, merge to main, then tag that commit (for example `v26.12.01`). The `version`
   job refuses a tag that does not match every version, whose YY.MM is more than a month from the
   build date, or whose commit is not on main. v26.11.02 cannot be rebuilt: its tag points at a
   commit whose version said 26.11.01. Before approving the `sign` job, compare the commit and the
   asset hashes in the manifest job's summary with what you expect.
7. The `version` job now refuses to build until steps 2 to 4 are done (it checks the environment's
   reviewers and tag policy, the tag ruleset, and that the key is not a repository secret). It
   cannot see the ruleset's bypass list: check by hand that only you are in it.
8. Automatic installs stay off by default. After the first release built from the locks, install
   it by hand on a Mac and a Windows PC, then turn "Install updates automatically" on there and
   confirm the next release installs itself. Only then change the `update_auto_install` default in
   `prefs.py` to on. Refresh the locks with `python tools/lock_bundle.py` (needs `uv`) whenever
   dependencies change.

## Risks

- The macOS and Windows install paths cannot run in Linux CI. They are covered by unit tests of the
  detection, the command lines, and the helper scripts, and must be tried once on real machines
  with a test release (an `-rc` tag is never offered by the check, so test with a full release on a
  spare machine or by pointing a dev build at it).
- The locked build path (wheelhouse, `-C requirement_installer_args`, digest-pinned `--target`
  images, Fedora 44, Flatpak 25.08) only runs on a tag push. It was checked piece by piece (the
  hashed build-tools install, hash-checked wheel downloads for every target, Briefcase's handling
  of the override and the Docker path mapping), not end to end. The first release after this change
  is the end-to-end test; an `-rc` tag runs it without publishing a full release.
- `MSIINSTALLPERUSER` only applies to dual-purpose packages. Briefcase's MSI asks per-user or
  per-machine when `system_installer` is unset, which is the case here. If `msiexec` fails, the app
  comes back on the old version, the failure is recorded, and the banner falls back to the link.
