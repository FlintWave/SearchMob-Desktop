## ADDED Requirements

### Requirement: Release built from a matching tag

The release workflow SHALL run on `v*` tag pushes only and SHALL fail before building when the tag
version (without `v` and any `-rc` suffix) differs from `version.py` or the `[tool.briefcase]`
version.

#### Scenario: Tag and version disagree

- **WHEN** `v26.12.01` is pushed while `version.py` says `26.11.02`
- **THEN** the workflow fails and no release is created

### Requirement: No release without its installers

The workflow SHALL create or update the GitHub release only after every required installer (dmg,
msi, deb, rpm), `SHA256SUMS`, `update-manifest.json`, and its signature exist, publishing them in a
single step. Packaging SHALL run non-interactively so a prompt cannot abort a leg.

#### Scenario: A required leg fails

- **WHEN** the macOS build fails
- **THEN** no release is created or changed

### Requirement: Installers built from hash-locked dependencies

Every installer listed in the signed manifest SHALL be built from hash-locked files only: pip and
Briefcase from a hashed lock, the app's runtime closure from a per-target hashed lock installed
with `--no-index` from a hash-checked wheelhouse, and Docker base images pinned by digest. The build
SHALL NOT use a pip cache.

#### Scenario: PyPI serves a different file

- **WHEN** PyPI serves a file whose hash is not in the lock
- **THEN** the download fails and no installer is built

### Requirement: Release controls checked before building

Before building, a job without an environment SHALL fail when `UPDATE_SIGNING_KEY` is visible to it
(a repository or organization secret), when the `release` environment lacks required reviewers or
a deployment policy limited to `v*` tags, or when no active tag ruleset restricts creating,
updating and deleting `v*` tags.

#### Scenario: Key stored as a repository secret

- **WHEN** `UPDATE_SIGNING_KEY` is set as a repository secret
- **THEN** the release fails before building

### Requirement: Manifest written without secrets

A job with no secrets SHALL write `update-manifest.json` listing exactly one `.dmg`, `.msi`, `.deb`
and `.rpm` with its published name, size and SHA-256, together with the app id, version and tag.
Two assets that would be published under the same name SHALL fail the job. The signing step SHALL
refuse a manifest that does not describe exactly the tag being released, and the publish step
SHALL check every installer against the manifest before publishing.

#### Scenario: Manifest lists every installer

- **WHEN** the dmg, msi, deb and rpm legs succeed
- **THEN** the manifest has one entry for each of them with its published name, size and SHA-256

#### Scenario: Installer changed after signing

- **WHEN** an installer's bytes differ from its manifest entry at publish time
- **THEN** nothing is published

### Requirement: Isolated signing job

A separate job running in the `release` GitHub environment SHALL sign the manifest with the
`UPDATE_SIGNING_KEY` secret (and `UPDATE_SIGNING_KEY_PASSWORD` when the key is encrypted). It SHALL
use only first-party `actions/*` steps pinned by full commit SHA, SHALL install its Python
dependencies with pinned hashes, and SHALL expose the secrets only to the signing step.

#### Scenario: Secret missing

- **WHEN** the `release` environment has no `UPDATE_SIGNING_KEY`
- **THEN** the signing job fails and nothing is published

### Requirement: Secrets never printed and minimal permissions

The signing tool SHALL never print or write the secret key or password, and every workflow job
SHALL default to `contents: read`, with `contents: write` only for the publish job.

#### Scenario: Signing log

- **WHEN** the signing step runs
- **THEN** its output contains only the key id and the signed file name

### Requirement: Publish only what the app can verify

Before publishing, the workflow SHALL verify the manifest signature with the same verifier and
compiled-in public keys the app uses.

#### Scenario: Placeholder keys

- **WHEN** the compiled-in keys are still placeholders
- **THEN** verification fails and the release is not published

### Requirement: Compatible with older clients

Releases SHALL keep publishing `SHA256SUMS` and the installers under the same sanitized names so
clients from before this change keep working.

#### Scenario: Old client

- **WHEN** a client that only knows `SHA256SUMS` sees a new release
- **THEN** it finds the `.dmg` or `.msi` and its checksum line as before
