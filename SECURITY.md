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
into a fresh private temporary folder (mode 0700) with no predictable file names.

Installs that happen without asking: the macOS app (when its folder is writable and it is not
running from a translocated or mounted location) and the per-user Windows install, each only while
the app is idle. Linux `.deb` / `.rpm` and per-machine Windows installs are verified the same way,
then opened in the system installer, which asks for the rights it needs; the app never elevates
itself. The Flatpak and source installs only show the release page.

The signing key is an environment secret of the `release` GitHub environment (never a repository
secret). That environment accepts only `v*` tags and needs the maintainer's approval for every run,
`v*` tags can only be created by the maintainer, and only the signing step sees the key. A release
is built only from a tag on `main` whose version matches the app. To check a release by hand with
the minisign tool (these are Ed25519 signatures; with minisign 2, use an Ed25519 public key as below):

```bash
minisign -Vm update-manifest.json -P <public key from update_keys.py>
sha256sum --ignore-missing -c SHA256SUMS
```
