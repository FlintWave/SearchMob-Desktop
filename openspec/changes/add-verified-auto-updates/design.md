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
hook that rejects any request (including redirect hops) that is not `https://` to `api.github.com`,
`github.com`, or a `*.githubusercontent.com` asset host. It replaces the rotating browser UA the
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
| Windows per-user | install root under `%LOCALAPPDATA%` | automatic: after exit, `msiexec /i <msi> /qn /norestart ALLUSERS=2 MSIINSTALLPERUSER=1`, then relaunch |
| Windows per-machine | any other root | hand-off: open the verified `.msi` (Windows asks for consent) |
| Linux `.deb` / `.rpm` | Briefcase root under `/usr`, `dpkg-query -S` or `rpm -qf` owns it | hand-off: open the verified package with `xdg-open` (the software centre asks for the password) |
| Flatpak | `FLATPAK_ID` or `/.flatpak-info` | link only |
| pip / source | not a Briefcase layout | link only |

Helpers run detached after SearchMob quits, because Windows locks running files and macOS should
not have its bundle replaced under it. Arguments are never built into a shell string: the macOS
helper is a fixed `/bin/sh -c` script that takes its paths as positional parameters, and the
Windows helper is a fixed PowerShell script whose paths are inserted as single-quoted literals
(single quotes doubled) and passed with `-EncodedCommand`, run by absolute path. Tools are called
by absolute path (`/usr/bin/hdiutil`, `/usr/bin/ditto`, `/usr/bin/open`, `%SystemRoot%` paths).

## Idle-only restart

`is_idle()` is a pure function used by a 15 second timer once an update is staged. SearchMob is
idle when all of these hold:

- no search running in the window (`_busy_ops` counts searches, AI answers, and update work);
- no search being served to a browser (`server/activity.py` counts in-flight `/search`,
  `/api/search`, `/suggest` and `/img` requests);
- no modal dialog open (Settings, wizard, message boxes);
- no keyboard or mouse input in the app for two minutes.

Clicking "Restart now" on the banner skips only the input quiet period. Before quitting, the app
records `update_attempted_version`. On the next start, if the running version is still older, the
attempt is recorded in `update_failed_version` and that version is no longer installed
automatically (the banner offers the link instead), so a broken installer cannot cause a restart
loop. A newer release clears it.

## Release workflow

Jobs, in order, on a `v*` tag push only (the extra `release: published` trigger is dropped; it made
every tag run twice and let a hand-made release sit empty while builds ran):

1. `version`: the tag (without `v` and any `-rc` suffix) must equal `version.py` and the
   `[tool.briefcase]` version.
2. `build`: unchanged matrix, plus `--no-input` everywhere and `--adhoc-sign` on Linux (Briefcase
   0.4.7 added a GPG prompt for system packages, which aborted the deb and rpm legs), Briefcase
   pinned to 0.4.7, and `cryptography<49` for the macOS bundle (the Intel slice has no 49+ wheel;
   the `[project]` range was widened by Dependabot, which broke the v26.11.02 macOS leg).
3. `manifest` (no secrets, `contents: read`): stage and rename assets, write `SHA256SUMS` and
   `update-manifest.json`, upload them as artifacts.
4. `sign` (environment `release`, `contents: read`, only first-party `actions/*` steps): installs
   hash-pinned `cryptography`, signs the manifest with `UPDATE_SIGNING_KEY` (and
   `UPDATE_SIGNING_KEY_PASSWORD`). The secrets are set only in the env of the signing step; the
   script reads them from the environment, never echoes them, and writes the key nowhere.
5. `publish` (`contents: write`): verifies the signature with the app's own verifier and the
   compiled-in keys (so a release the app cannot verify is never published), then publishes every
   file, including `SHA256SUMS`, in one `softprops/action-gh-release` step.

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
   asks for a password, writes `main.key`, `main.pub`, `backup.key`, `backup.pub` with owner-only
   permissions, and prints the two public keys and the `gh secret set` commands. Keep `backup.key`
   offline. If you make keys with the minisign program instead, minisign 2 needs `-G -E`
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

## Risks

- The macOS and Windows install paths cannot run in Linux CI. They are covered by unit tests of the
  detection, the command lines, and the helper scripts, and must be tried once on real machines
  with a test release (an `-rc` tag is never offered by the check, so test with a full release on a
  spare machine or by pointing a dev build at it).
- Bundle dependencies (PySide6 and the rest of the app's requirements) are still resolved by
  Briefcase from the version ranges in `pyproject.toml` at build time, not from a hashed lock.
  Briefcase, the actions and the signing dependencies are pinned. A hashed lock for the bundle is
  follow-up work.
- `MSIINSTALLPERUSER` only applies to dual-purpose packages. Briefcase's MSI asks per-user or
  per-machine when `system_installer` is unset, which is the case here. If `msiexec` fails, the app
  comes back on the old version, the failure is recorded, and the banner falls back to the link.
