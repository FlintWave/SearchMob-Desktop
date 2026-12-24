#!/usr/bin/env python3
"""Update-signing tool for SearchMob Desktop releases (minisign-compatible, Ed25519).

Subcommands:

  keygen    Make the main and backup keypairs in a folder OUTSIDE this repo. Prints only the
            public keys and the `gh secret set` commands. Run this yourself, on a trusted machine.
  manifest  Write update-manifest.json for the staged release assets (CI, no secrets).
  sign      Check the manifest describes this tag, then sign it with the key in
            $UPDATE_SIGNING_KEY (CI signing job only).
  verify    Verify a signed manifest with the public keys compiled into the app and, with --dist,
            that every installer matches its size and SHA-256 (CI publish job).

Keys and signatures use the minisign Ed25519 formats (https://jedisct1.github.io/minisign/), so
`minisign -V -P <public key> -m update-manifest.json` also verifies a release by hand. This tool
makes Ed25519 keys and prehashed (`ED`) signatures itself and never calls the minisign program, so
the result does not depend on its version. Minisign 2 makes SLH-DSA keys by default; a key made
with it only works here if it was made with `minisign -G -E` (Ed25519), and any other key is
refused with a clear error. Secret keys are encrypted with scrypt as minisign does unless
`--no-password` is given; the main and backup keys get separate passwords, so the backup kept
offline stays safe if the main key's password leaks with the release secret.

Release-candidate tags (vYY.MM.VV-rc.N) are signed too, so a test release exercises the whole
pipeline, but the app never installs them: it only reads the latest full release and refuses a
manifest whose tag carries a suffix.

Only the standard library and `cryptography` are needed. Nothing here ever prints a secret key or
password.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import importlib.util
import json
import os
import re
import secrets
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_ID = "searchmob-desktop"
# Installers described by the signed manifest: exactly one of each. The Flatpak is published (and
# listed in SHA256SUMS) but not in the manifest: the app never installs it, it only links to it,
# and it is the one build not made from the hash-locked dependency files.
MANIFEST_SUFFIXES = (".dmg", ".msi", ".deb", ".rpm")
_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
MANIFEST_NAME = "update-manifest.json"
SIGNATURE_NAME = "update-manifest.json.minisig"

SIG_ALG = b"Ed"
PREHASHED_ALG = b"ED"
KDF_SCRYPT = b"Sc"
KDF_NONE = b"\x00\x00"
CKSUM_ALG = b"B2"
# libsodium crypto_pwhash_scryptsalsa208sha256_{OPS,MEM}LIMIT_SENSITIVE, minisign's defaults.
OPSLIMIT_SENSITIVE = 33554432
MEMLIMIT_SENSITIVE = 1073741824
_TAG_RE = re.compile(r"v(\d{2})\.(\d{2})\.(\d{2})(-rc[.A-Za-z0-9-]*)?", re.ASCII)


class ToolError(Exception):
    pass


# --- minisign key handling ----------------------------------------------------------------------


@dataclass(frozen=True)
class SecretKey:
    key_id: bytes
    seed: bytes  # 32-byte Ed25519 seed
    public: bytes  # 32-byte public key


def _scrypt_params(opslimit: int, memlimit: int) -> tuple[int, int, int]:
    """libsodium's pickparams for scryptsalsa208sha256: returns (N, r, p)."""
    opslimit = max(opslimit, 32768)
    r = 8
    if opslimit < memlimit // 32:
        p = 1
        max_n = opslimit // (r * 4)
        n_log2 = 1
        while n_log2 < 63 and (1 << n_log2) <= max_n // 2:
            n_log2 += 1
    else:
        max_n = memlimit // (r * 128)
        n_log2 = 1
        while n_log2 < 63 and (1 << n_log2) <= max_n // 2:
            n_log2 += 1
        max_rp = min((opslimit // 4) // (1 << n_log2), 0x3FFFFFFF)
        p = max(1, max_rp // r)
    return 1 << n_log2, r, p


def _kdf_stream(password: bytes, salt: bytes, opslimit: int, memlimit: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    n, r, p = _scrypt_params(opslimit, memlimit)
    return Scrypt(salt=salt, length=104, n=n, r=r, p=p).derive(password)


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def _checksum(key_id: bytes, seed: bytes, public: bytes) -> bytes:
    return hashlib.blake2b(SIG_ALG + key_id + seed + public, digest_size=32).digest()


def encode_secret_key(
    key: SecretKey,
    password: str | None,
    *,
    opslimit: int = OPSLIMIT_SENSITIVE,
    memlimit: int = MEMLIMIT_SENSITIVE,
) -> str:
    keynum = key.key_id + key.seed + key.public + _checksum(key.key_id, key.seed, key.public)
    salt = secrets.token_bytes(32)
    if password:
        keynum = _xor(keynum, _kdf_stream(password.encode("utf-8"), salt, opslimit, memlimit))
        kdf, comment = KDF_SCRYPT, "minisign encrypted secret key"
    else:
        kdf, comment = KDF_NONE, "minisign unencrypted secret key"
    blob = SIG_ALG + kdf + CKSUM_ALG + salt + struct.pack("<QQ", opslimit, memlimit) + keynum
    return f"untrusted comment: {comment}\n{base64.b64encode(blob).decode()}\n"


def decode_secret_key(text: str, password: str | None) -> SecretKey:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if lines and lines[0].startswith("untrusted comment:"):
        lines = lines[1:]
    if len(lines) != 1:
        raise ToolError("The signing key is not a minisign secret key.")
    try:
        blob = base64.b64decode(lines[0], validate=True)
    except ValueError as exc:
        raise ToolError("The signing key is not valid base64.") from exc
    if len(blob) != 158 or blob[:2] != SIG_ALG or blob[4:6] != CKSUM_ALG:
        raise ToolError("The signing key is not an Ed25519 minisign secret key.")
    kdf = blob[2:4]
    salt = blob[6:38]
    opslimit, memlimit = struct.unpack("<QQ", blob[38:54])
    keynum = blob[54:158]
    if kdf == KDF_SCRYPT:
        if not password:
            raise ToolError("The signing key is encrypted but no password was given.")
        keynum = _xor(keynum, _kdf_stream(password.encode("utf-8"), salt, opslimit, memlimit))
    elif kdf != KDF_NONE:
        raise ToolError("The signing key uses an unknown key derivation.")
    key_id, seed, public, chk = keynum[:8], keynum[8:40], keynum[40:72], keynum[72:104]
    if kdf == KDF_NONE and chk == bytes(32):
        # minisign 0.12 leaves the checksum zero in unencrypted (-W) keys; check the key pair
        # itself instead.
        if _public_from_seed(seed) != public:
            raise ToolError("The signing key is damaged.")
    elif not secrets.compare_digest(chk, _checksum(key_id, seed, public)):
        raise ToolError("Wrong password, or the signing key is damaged.")
    return SecretKey(key_id=key_id, seed=seed, public=public)


def _public_from_seed(seed: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()


def encode_public_key(key_id: bytes, public: bytes) -> str:
    return base64.b64encode(SIG_ALG + key_id + public).decode()


def key_id_hex(key_id: bytes) -> str:
    return key_id[::-1].hex().upper()


def generate_key() -> SecretKey:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.generate()
    return SecretKey(
        key_id=secrets.token_bytes(8),
        seed=private.private_bytes_raw(),
        public=private.public_key().public_bytes_raw(),
    )


def sign_bytes(key: SecretKey, message: bytes, trusted_comment: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if "\n" in trusted_comment or "\r" in trusted_comment:
        raise ToolError("The trusted comment must be one line.")
    private = Ed25519PrivateKey.from_private_bytes(key.seed)
    if private.public_key().public_bytes_raw() != key.public:
        raise ToolError("The signing key is inconsistent.")
    signature = private.sign(hashlib.blake2b(message, digest_size=64).digest())
    global_sig = private.sign(signature + trusted_comment.encode("utf-8"))
    return (
        "untrusted comment: signature from SearchMob Desktop release key\n"
        f"{base64.b64encode(PREHASHED_ALG + key.key_id + signature).decode()}\n"
        f"trusted comment: {trusted_comment}\n"
        f"{base64.b64encode(global_sig).decode()}\n"
    )


# --- keygen ------------------------------------------------------------------------------------


def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


# Folder names of common sync clients. Keys in a synced folder are copied to someone's cloud.
_SYNCED_NAMES = (
    "dropbox",
    "onedrive",
    "google drive",
    "googledrive",
    "my drive",
    "icloud drive",
    "mobile documents",
    "nextcloud",
    "owncloud",
    "seafile",
    "pcloud",
    "pcloud drive",
    "box",
    "box sync",
    "megasync",
    "syncthing",
    "resilio sync",
    "tresorit",
    "proton drive",
    "cloudstorage",
)
_SYNC_MARKERS = (".stfolder", ".dropbox", ".sync", ".nextcloudsync.log", ".owncloudsync.log")


def unsafe_key_location(target: Path) -> str | None:
    """Why `target` is a bad place for secret keys, or None if it looks fine.

    Refuses this repository, any git work tree (a `.git` entry in the folder or a parent), and
    folders inside common sync clients (by folder name or marker file).
    """
    if _inside(target, REPO_ROOT):
        return f"inside the repository ({REPO_ROOT})"
    for folder in (target, *target.parents):
        if (folder / ".git").exists():
            return f"inside a git work tree ({folder})"
        lowered = folder.name.lower()
        if lowered in _SYNCED_NAMES or lowered.startswith(("onedrive", "dropbox", "google drive")):
            return f"inside what looks like a synced folder ({folder})"
        if any((folder / marker).exists() for marker in _SYNC_MARKERS):
            return f"inside what looks like a synced folder ({folder})"
    return None


def _write_new(path: Path, text: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def keygen(
    out_dir: Path,
    password: str | None,
    *,
    backup_password: str | None = None,
    opslimit: int = OPSLIMIT_SENSITIVE,
    memlimit: int = MEMLIMIT_SENSITIVE,
) -> dict[str, str]:
    """Write main/backup keypairs into `out_dir` (outside the repo). Returns name -> public key.

    `password` encrypts the main key, `backup_password` the backup key (None: unencrypted). They
    must differ when both are set: the main key's password is stored as a release secret, and the
    backup has to survive that secret leaking.
    """
    if password and backup_password and password == backup_password:
        raise ToolError("Use a different password for the backup key.")
    target = out_dir.expanduser().resolve()
    reason = unsafe_key_location(target)
    if reason is not None:
        raise ToolError(f"Refusing to write keys {reason}. Pick a private local folder.")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(target, 0o700)
    for name in ("main", "backup"):
        for suffix in (".key", ".pub"):
            if (target / f"{name}{suffix}").exists():
                raise ToolError(f"{target / (name + suffix)} already exists; not overwriting.")
    publics: dict[str, str] = {}
    for name, secret in (("main", password), ("backup", backup_password)):
        key = generate_key()
        pub = encode_public_key(key.key_id, key.public)
        _write_new(
            target / f"{name}.key",
            encode_secret_key(key, secret, opslimit=opslimit, memlimit=memlimit),
            0o600,
        )
        _write_new(
            target / f"{name}.pub",
            f"untrusted comment: minisign public key {key_id_hex(key.key_id)}\n{pub}\n",
            0o644,
        )
        publics[name] = pub
    return publics


# --- manifest ----------------------------------------------------------------------------------


def parse_tag(tag: str) -> str:
    match = _TAG_RE.fullmatch(tag)
    if match is None:
        raise ToolError(f"Not a release tag: {tag!r} (expected vYY.MM.VV or vYY.MM.VV-rc.N).")
    return ".".join(match.group(i) for i in (1, 2, 3))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _installers(dist: Path) -> list[Path]:
    return [
        path
        for path in sorted(dist.iterdir())
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in MANIFEST_SUFFIXES
    ]


def build_manifest(dist: Path, tag: str) -> bytes:
    version = parse_tag(tag)
    assets = []
    for path in _installers(dist):
        if not _NAME_RE.fullmatch(path.name):
            raise ToolError(f"Asset name is not sanitized: {path.name!r}")
        assets.append({"name": path.name, "size": path.stat().st_size, "sha256": _sha256(path)})
    if not assets:
        raise ToolError(f"No installers found in {dist}.")
    manifest = {"schema": 1, "app": APP_ID, "version": version, "tag": tag, "assets": assets}
    data = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    check_manifest(data, tag)
    return data


def check_manifest(data: bytes, tag: str) -> list[dict[str, object]]:
    """Refuse a manifest that does not describe exactly this release. Returns its assets.

    It must be for this app, tag and version, and list exactly one installer of each kind in
    `MANIFEST_SUFFIXES`, with sanitized, unique names, positive sizes and SHA-256 digests.
    """
    version = parse_tag(tag)
    try:
        manifest = json.loads(data)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ToolError("The manifest is not valid JSON.") from exc
    if not isinstance(manifest, dict):
        raise ToolError("The manifest is not a JSON object.")
    if (
        manifest.get("schema") != 1
        or manifest.get("app") != APP_ID
        or manifest.get("tag") != tag
        or manifest.get("version") != version
    ):
        raise ToolError("The manifest does not describe this tag.")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        raise ToolError("The manifest lists no installers.")
    names: set[str] = set()
    kinds: dict[str, int] = {}
    for asset in assets:
        if not isinstance(asset, dict) or set(asset) != {"name", "size", "sha256"}:
            raise ToolError("A manifest entry is malformed.")
        name, size, digest = asset["name"], asset["size"], asset["sha256"]
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise ToolError(f"Asset name is not sanitized: {name!r}")
        if name in names:
            raise ToolError(f"Duplicate asset name in the manifest: {name}")
        names.add(name)
        suffix = Path(name).suffix.lower()
        if suffix not in MANIFEST_SUFFIXES:
            raise ToolError(f"Not an installer the app updates from: {name}")
        kinds[suffix] = kinds.get(suffix, 0) + 1
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ToolError(f"Bad size for {name}")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ToolError(f"Bad SHA-256 for {name}")
    wrong = [s for s in MANIFEST_SUFFIXES if kinds.get(s) != 1]
    if wrong:
        raise ToolError(f"The manifest needs exactly one of each installer; check {wrong}.")
    return assets


def check_dist(data: bytes, tag: str, dist: Path) -> None:
    """Every installer in `dist` is in the manifest, with the size and SHA-256 recorded there."""
    assets = {str(a["name"]): a for a in check_manifest(data, tag)}
    present = {path.name: path for path in _installers(dist)}
    if set(present) != set(assets):
        missing, extra = sorted(set(assets) - set(present)), sorted(set(present) - set(assets))
        raise ToolError(
            f"The installers do not match the manifest: missing {missing}, extra {extra}"
        )
    for name, path in present.items():
        entry = assets[name]
        if path.stat().st_size != entry["size"] or _sha256(path) != entry["sha256"]:
            raise ToolError(f"{name} does not match its size or SHA-256 in the manifest.")


# --- verify (with the app's own code) -----------------------------------------------------------


def _load_app_module(name: str) -> ModuleType:
    path = REPO_ROOT / "src" / "searchmob_desktop" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_searchmob_{name}", path)
    if spec is None or spec.loader is None:
        raise ToolError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def verify(manifest: bytes, signature: str, tag: str, pubkeys: list[str] | None = None) -> str:
    """Verify with the app's minisign verifier and compiled-in keys. Returns the signing key id."""
    minisign = _load_app_module("minisign")
    if pubkeys is None:
        keys_mod = _load_app_module("update_keys")
        pubkeys = [v for _n, v in keys_mod.UPDATE_PUBLIC_KEYS if not keys_mod.is_placeholder(v)]
    if not pubkeys:
        raise ToolError(
            "update_keys.py still holds placeholders: paste the real public keys before releasing."
        )
    keys = [minisign.parse_public_key(k) for k in pubkeys]
    try:
        sig = minisign.verify(manifest, signature, keys)
    except minisign.MinisignError as exc:
        raise ToolError(f"Manifest signature does not verify: {exc}") from exc
    check_manifest(manifest, tag)
    return str(key_id_hex(sig.key_id))


# --- CLI ---------------------------------------------------------------------------------------


def _ask_password(which: str) -> str:
    password = getpass.getpass(f"Password for the {which} key: ")
    if not password or password != getpass.getpass("Repeat the password: "):
        raise ToolError("Passwords were empty or did not match.")
    return password


def _cmd_keygen(args: argparse.Namespace) -> int:
    password: str | None = None
    backup_password: str | None = None
    if not args.no_password:
        password = _ask_password("main")
        backup_password = _ask_password("backup (a different one)")
    else:
        print("WARNING: writing UNENCRYPTED secret keys.", file=sys.stderr)
    out = Path(args.out)
    publics = keygen(out, password, backup_password=backup_password)
    out = out.expanduser().resolve()
    print(f"Wrote main and backup keypairs to {out} (secret keys are mode 0600).\n")
    print("Paste these into src/searchmob_desktop/update_keys.py:")
    print(f'    ("main", "{publics["main"]}"),')
    print(f'    ("backup", "{publics["backup"]}"),\n')
    print("Add the main secret key to the release environment:")
    print(
        "    gh secret set UPDATE_SIGNING_KEY --env release -R FlintWave/SearchMob-Desktop"
        f' < "{out / "main.key"}"'
    )
    if password:
        print(
            "    gh secret set UPDATE_SIGNING_KEY_PASSWORD --env release"
            " -R FlintWave/SearchMob-Desktop"
        )
        print("    (it prompts for the password; type the main key's password)")
    print("\nKeep backup.key and its password offline, apart from each other. Never commit either")
    print(".key file.")
    return 0


def _cmd_manifest(args: argparse.Namespace) -> int:
    data = build_manifest(Path(args.dist), args.tag)
    Path(args.out).write_bytes(data)
    print(f"Wrote {args.out}")
    return 0


def _cmd_sign(args: argparse.Namespace) -> int:
    key_text = os.environ.get(args.key_env, "")
    if not key_text.strip():
        raise ToolError(f"${args.key_env} is not set; add the secret to the release environment.")
    message = Path(args.file).read_bytes()
    # Sign only a manifest that describes this exact release (tag, version, app, one installer
    # of each kind): a reviewer approves the tag, so the signature must not cover anything else.
    check_manifest(message, args.tag)
    password = os.environ.get(args.password_env) or None
    key = decode_secret_key(key_text, password)
    comment = f"{APP_ID} {args.tag} file:{Path(args.file).name}"
    Path(args.out).write_text(sign_bytes(key, message, comment), encoding="utf-8")
    print(f"Signed {Path(args.file).name} with key {key_id_hex(key.key_id)}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    data = Path(args.file).read_bytes()
    key = verify(data, Path(args.signature).read_text(encoding="utf-8"), args.tag)
    print(f"Manifest for {args.tag} verifies with key {key}")
    if args.dist:
        check_dist(data, args.tag, Path(args.dist))
        print(f"Every installer in {args.dist} matches the manifest")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("keygen", help="make main and backup keypairs outside the repo")
    p.add_argument("--out", required=True, help="folder for the keys (outside this repository)")
    p.add_argument("--no-password", action="store_true", help="write unencrypted secret keys")
    p.set_defaults(func=_cmd_keygen)

    p = sub.add_parser("manifest", help="write update-manifest.json for staged assets")
    p.add_argument("--dist", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=_cmd_manifest)

    p = sub.add_parser("sign", help="sign a file with the key in an environment variable")
    p.add_argument("--file", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--key-env", default="UPDATE_SIGNING_KEY")
    p.add_argument("--password-env", default="UPDATE_SIGNING_KEY_PASSWORD")
    p.set_defaults(func=_cmd_sign)

    p = sub.add_parser("verify", help="verify a signed manifest with the compiled-in keys")
    p.add_argument("--file", required=True)
    p.add_argument("--signature", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--dist", help="also check the installers in this folder against the manifest")
    p.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
