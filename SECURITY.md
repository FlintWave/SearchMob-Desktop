# Security Policy

SearchMob Desktop handles people's search activity, so we take security and privacy seriously.

## Reporting a vulnerability

**Please do not open a public issue for security vulnerabilities.**

Use GitHub's private vulnerability reporting:
**Security → Report a vulnerability** (Private Vulnerability Reporting) on this repository.

Please include: a description, steps to reproduce, affected version/commit, and impact. We aim to
acknowledge reports within 7 days and to coordinate a fix and disclosure timeline with you.

If you cannot use GitHub's private reporting, contact the maintainer at **flintwave@tuta.com**. Email
is not encrypted in transit by default, so use it only to request a secure channel, not to send the
vulnerability details themselves.

## Scope

In scope: the SearchMob Desktop app, its local HTTP server, the encrypted storage layer, the
metasearch privacy proxy, the update-check path, and the build/release pipeline. Of particular
interest:

- Anything that leaks user queries or identity to upstream engines or third parties.
- Bypasses of the loopback-only binding (the local server must never be reachable off-device unless
  the user has explicitly enabled network mode, and even then only as configured).
- Weaknesses in encryption-at-rest or the optional zero-knowledge passphrase mode.
- Supply-chain issues in Python dependencies, the build, or CI.

## Good to know

- The app contains no telemetry and collects no analytics or device identifiers.
- The only outbound traffic is the searches you run, plus an optional once-a-day update check to
  GitHub that you can turn off in settings. The check is a plain HTTPS GET to `api.github.com`
  with the fixed User-Agent `SearchMob-Desktop`, no cookies, no identifiers and no telemetry. It
  ignores proxy environment variables and `.netrc`, and refuses any redirect that is not HTTPS to
  GitHub.
- Release installers are currently **unsigned** (ad-hoc signed on Windows/macOS), so they trigger
  SmartScreen / Gatekeeper warnings; Authenticode signing and Apple notarization are planned.
  Verify any download against the published `SHA256SUMS` before installing.
- Third-party GitHub Actions are pinned by commit SHA.

## Signed updates

Every release built by the current release workflow carries `update-manifest.json` (the version,
plus the name, size and SHA-256 of every installer) and `update-manifest.json.minisig`, an
Ed25519 signature in [minisign](https://jedisct1.github.io/minisign/) format. The app has two public keys compiled in
(`src/searchmob_desktop/update_keys.py`, a main key and an offline backup) and installs an update
only if all of these hold:

- the signature verifies with one of those keys;
- the manifest's version equals the release tag, is newer than the running version, and is not
  older than the highest version the app has accepted before (no downgrades or replays);
- the installer's size is within the cap and matches the manifest, and so does its SHA-256.

Anything else is refused and the app shows the release page instead. Downloads go over HTTPS only,
to `api.github.com`, `github.com` and GitHub's release-asset hosts
(`release-assets.githubusercontent.com`, `objects.githubusercontent.com`), into a fresh private
folder (mode 0700, inside the user's own profile on Windows) with no predictable file names.

Release-candidate tags (`v26.12.01-rc.1`) are built and signed like any release so the pipeline can
be tested, but they are published as pre-releases and the app never installs them: it reads only
the latest full release and refuses a manifest whose tag carries a suffix.

Manifests have no expiry date. A signed manifest stays valid for its version forever; rollback
protection (never below the highest version accepted) keeps an old one from being replayed as an
upgrade, but nothing stops a network attacker from hiding newer releases (a freeze). The update
check runs over HTTPS to GitHub, which makes that attack hard, and the app keeps showing the
newest release it has seen.

### Automatic installs

Automatic installs are **off by default** and stay off until a release has been built from the
hash-locked dependency files (see below) and tried on real machines; turn them on in Settings,
Updates. With them on, the app installs without asking: the macOS app (when its folder is writable
and it is not running from a translocated or mounted location) and the per-user Windows install.
It restarts itself only when nothing is running, no dialog is open, there has been no input for
ten minutes, and the window is hidden, minimized or in the background; it relaunches without taking
focus. Requests served to browsers hold off a restart for at most 30 minutes. If an install fails,
that version is not tried automatically again, and the banner offers the download instead.

Linux `.deb` / `.rpm` and per-machine Windows installs are verified the same way, then opened in
the system installer, which asks for the rights it needs; the app never elevates itself. The
Linux package is handed over from a private folder under your Downloads folder (not /tmp, which
sandboxed installers such as the snap App Center cannot read) and removed after a day. The Flatpak
and source installs only show the release page.

On macOS the new bundle replaces the old one by a rename; it is written by the app itself, so it
carries no quarantine flag and Gatekeeper does not check it again. Its integrity comes from the
signed SHA-256 instead. On macOS 13 and later, App Management (System Settings, Privacy & Security)
may stop the app from replacing a bundle in /Applications; the swap then fails, the old app keeps
running, and the banner offers the download.

### Release pipeline

Installers the app updates from are built from hash-locked files: pip and Briefcase from
`requirements/build-tools.txt`, the app's runtime closure from `requirements/bundle/<target>.txt`
(installed with `--no-index` from a wheelhouse filled by `pip download --require-hashes`), Docker
base images pinned by digest, and no pip cache. Briefcase's own downloads are pinned by Briefcase
0.4.7 (templates by commit, support packages and WiX by hash). The Flatpak is not built from the
locks and is not in the signed manifest.

The release workflow is designed to depend on these repository settings. They are owner steps;
the workflow's `version` job checks the ones its token can read and refuses to build without them:

- the signing key is an environment secret of the `release` GitHub environment, never a repository
  or organization secret (checked);
- the `release` environment has required reviewers (checked) and admits only `v*` tags (checked);
- an active tag ruleset restricts creating, updating and deleting `v*` tags (checked), with only
  the maintainer allowed to bypass it (not visible to the workflow token; check by hand);
- only the signing step sees the key.

A release is built only from a tag on `main` whose version matches the app. To check a release by
hand with the minisign tool (these are Ed25519 signatures; with minisign 2, use an Ed25519 public
key as below):

```bash
minisign -Vm update-manifest.json -P <public key from update_keys.py>
sha256sum --ignore-missing -c SHA256SUMS
```
