# Tasks: add-verified-auto-updates

Built on branch `fix/verified-updates`.

## 0. Unblock CI

- [x] Fix the pre-existing ruff format/import failures and the `[tool.briefcase]` version drift
      that keep `main` red.

## 1. Verification core

- [x] `minisign.py`: parse minisign public keys and signatures; verify prehashed `ED` file
      signature and the trusted-comment global signature with `cryptography` Ed25519.
- [x] `update_keys.py`: main and backup public keys as clearly marked placeholders; placeholders
      are ignored by the verifier.
- [x] `update_manifest.py`: parse and verify the manifest (schema, app id, tag, version, rollback
      floor, asset name/size/hash rules).
- [x] Tests with throwaway keys made at test time: good signature, tampered manifest, tampered
      trusted comment, wrong key, legacy `Ed` refused, placeholder keys, tag/version mismatch,
      downgrade and rollback refusal, bad asset entries.

## 2. Network and download

- [x] `update.py`: `make_update_client()` (fixed UA, HTTPS and host allowlist on every hop, no
      cookies, no env proxies); release tag, draft/prerelease fields; manifest asset lookup.
- [x] `update_download.py`: bounded small-file fetch; asset download into a private `mkdtemp`
      with exact size and SHA-256 checks; cleanup on failure.
- [x] Tests: redirect to HTTP refused, foreign host refused, size and hash mismatch, oversized
      body, temp dir is 0700 and removed on failure, no-manifest release returns link-only.

## 3. Install and restart

- [x] `update_install.py`: install detection, per-platform plan, macOS staging, helper command
      construction, `is_idle()`, attempted/failed version bookkeeping.
- [x] `server/activity.py` + middleware hook: count in-flight served searches.
- [x] Prefs: `update_auto_install`, `update_highest_seen_code`, `update_attempted_version`,
      `update_failed_version`.
- [x] Main window: auto prepare on check, idle timer, banner states, Restart now, hand-off and
      link fallbacks; Settings: "Install updates automatically".
- [x] CLI: use the update client.
- [x] Tests: detection per platform, helper scripts take paths as data, idle rules, off switch,
      failed-attempt bookkeeping, banner wiring.

## 4. Release pipeline

- [x] `tools/update_signing.py`: `keygen` (outside the repo, encrypted minisign keys, prints only
      public keys and the `gh secret set` command), `manifest`, `sign`, `verify`.
- [x] `tools/release-signing-requirements.txt`: hash-pinned `cryptography`, `cffi`, `pycparser`.
- [x] `release.yml`: tag-only trigger, version job, non-interactive Briefcase with Linux
      `--adhoc-sign`, macOS `cryptography<49`, manifest job, `release`-environment sign job,
      verify-then-publish job.
- [x] Tests: keygen refuses a folder inside the repo, sign/verify round trip, encrypted key round
      trip, manifest writer output.

## 5. Hardening after review

- [x] Version and manifest regexes use fullmatch with ASCII digits.
- [x] Whole-transfer deadlines for the manifest, signature and installer downloads.
- [x] Refuse a prepared update whose files became symlinks or moved; remove stale download and
      staging folders at startup.
- [x] `keygen` refuses git work trees and synced folders; non-Ed25519 keys fail clearly.
- [x] Test that `.netrc` credentials are never sent; interop tests against the real minisign.
- [x] Release `version` job: every version place, date window, tagged commit on main; step
      summary of commit and hashes before signing; `persist-credentials: false` everywhere.
- [x] GUI tests dispose leftover windows (the suite segfaulted, also on main).

## 6. Second review

- [x] Hash-locked builds: `tools/lock_bundle.py`, `requirements/build-tools.txt`,
      `requirements/bundle/<target>.txt`, hash-checked wheelhouse with `--no-index`, Docker images
      by digest, Fedora 44, Flatpak runtime 25.08, no pip cache; Flatpak out of the manifest.
- [x] `update_auto_install` defaults to off until a locked release is verified.
- [x] `tools/release_checks.py`: version gate (moved out of the workflow) and release-controls
      check (repository secret, environment reviewers and tag policy, tag ruleset).
- [x] Idle tick: re-read prefs and drop a staged update when switched off; Settings stops the
      timer; failure on a tick records the version and only changes the banner.
- [x] Idle rule: ten-minute quiet period, window hidden, minimized or inactive, served requests
      capped at 30 minutes; background relaunch without focus.
- [x] Windows helper: `Wait-Process -Timeout 120`, wait on every copy of the exe, give up without
      installing; private folder must be in the user's profile; install.log kept a week.
- [x] Single-instance `QLockFile` plus update-in-progress marker, both stale-safe.
- [x] Cancellable `AsyncWorker`; quitting cancels a download and removes the partial file.
- [x] Linux hand-off from `~/Downloads/SearchMob-update-XXXX/`, cleaned up after a day.
- [x] Exact update hosts (no `*.githubusercontent.com`); `dpkg-query` and `rpm` by absolute path.
- [x] Sign checks the manifest first; `verify --dist` checks installer hashes; duplicate asset
      names fail; separate main and backup key passwords.
- [x] CI interop against Ubuntu's minisign plus the 0.12 and 2.0.1 releases (pinned by SHA-256).
- [x] `SECURITY.md`: required settings, no quarantine on the swapped bundle, App Management,
      no manifest expiry, rc tags.

## 7. Docs and verification

- [x] `SECURITY.md`, `README.md`, `CHANGELOG.md` describe the signed updates and what stays manual.
- [x] ruff, mypy, pytest green locally and in the "Lint and test" check.
- [ ] Owner: create keys, environment, tag ruleset and environment secrets, paste public keys
      (see design "Owner steps").
- [x] Workflow commits pushed (the token now has the workflow scope).
- [ ] Owner: after the first locked release installs by hand on macOS and Windows, turn the
      `update_auto_install` default on (design "Owner steps" 8).
- [ ] Owner: try one real update on Windows and macOS before relying on it.
