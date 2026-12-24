"""tools/update_signing.py: keygen, minisign key files, manifest, sign and verify."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from searchmob_desktop import minisign
from searchmob_desktop.update_manifest import parse_manifest, verify_manifest
from tests.update.support import REPO_ROOT, code, signing_tool

# Small scrypt cost so tests stay fast; the real default is minisign's (1 GiB).
FAST = {"opslimit": 32768, "memlimit": 16 * 1024 * 1024}


def test_keygen_refuses_a_folder_inside_the_repository() -> None:
    tool = signing_tool()
    with pytest.raises(tool.ToolError, match="inside the repository"):
        tool.keygen(REPO_ROOT / "keys", None, **FAST)
    assert not (REPO_ROOT / "keys").exists()


def test_keygen_writes_private_key_files(tmp_path: Path) -> None:
    tool = signing_tool()
    out = tmp_path / "keys"
    publics = tool.keygen(out, "pw", **FAST)
    assert set(publics) == {"main", "backup"}
    assert publics["main"] != publics["backup"]
    for name in ("main", "backup"):
        key_file = out / f"{name}.key"
        assert key_file.exists() and (out / f"{name}.pub").exists()
        if sys.platform != "win32":
            assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        secret = tool.decode_secret_key(key_file.read_text(), "pw")
        assert tool.encode_public_key(secret.key_id, secret.public) == publics[name]
        assert minisign.parse_public_key(publics[name]).raw == secret.public
    if sys.platform != "win32":
        assert stat.S_IMODE(out.stat().st_mode) == 0o700


def test_keygen_never_overwrites(tmp_path: Path) -> None:
    tool = signing_tool()
    tool.keygen(tmp_path, None, **FAST)
    with pytest.raises(tool.ToolError, match="already exists"):
        tool.keygen(tmp_path, None, **FAST)


def test_wrong_password_is_refused(tmp_path: Path) -> None:
    tool = signing_tool()
    tool.keygen(tmp_path, "right", **FAST)
    with pytest.raises(tool.ToolError):
        tool.decode_secret_key((tmp_path / "main.key").read_text(), "wrong")
    with pytest.raises(tool.ToolError):
        tool.decode_secret_key((tmp_path / "main.key").read_text(), None)


def test_unencrypted_key_round_trip() -> None:
    tool = signing_tool()
    key = tool.generate_key()
    text = tool.encode_secret_key(key, None, **FAST)
    assert tool.decode_secret_key(text, None) == key


def test_keygen_cli_prints_public_keys_and_gh_command_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tool = signing_tool()
    out = tmp_path / "k"
    assert tool.main(["keygen", "--out", str(out), "--no-password"]) == 0
    printed = capsys.readouterr().out
    secret_blob = (out / "main.key").read_text().splitlines()[1]
    assert secret_blob not in printed
    assert (
        "gh secret set UPDATE_SIGNING_KEY --env release -R FlintWave/SearchMob-Desktop"
        f' < "{out.resolve() / "main.key"}"' in printed
    )
    for name in ("main", "backup"):
        pub = (out / f"{name}.pub").read_text().splitlines()[1]
        assert f'("{name}", "{pub}")' in printed


INSTALLERS = {
    "SearchMob.Desktop-26.12.01.dmg": b"dmg",
    "SearchMob.Desktop-26.12.01.msi": b"msi",
    "searchmob-desktop_26.12.01-1_amd64.deb": b"deb",
    "searchmob-desktop-26.12.01-1.fc44.x86_64.rpm": b"rpm",
}


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    for name, body in INSTALLERS.items():
        (dist / name).write_bytes(body)
    (dist / "SearchMob_Desktop-26.12.01-x86_64.flatpak").write_bytes(b"flatpak")
    (dist / "SHA256SUMS").write_text("ignored\n")
    return dist


def test_manifest_is_what_the_app_parses(tmp_path: Path) -> None:
    tool = signing_tool()
    data = tool.build_manifest(_dist(tmp_path), "v26.12.01")
    manifest = parse_manifest(data)
    assert manifest.tag == "v26.12.01"
    # The Flatpak is link-only, so it is published but not in the signed manifest.
    assert sorted(a.name for a in manifest.assets) == sorted(INSTALLERS)
    assert json.loads(data)["version"] == "26.12.01"


def test_manifest_refuses_unsanitized_names_and_empty_dist(tmp_path: Path) -> None:
    tool = signing_tool()
    dist = _dist(tmp_path)
    (dist / "bad name.exe.rpm").write_bytes(b"x")
    with pytest.raises(tool.ToolError, match="sanitized"):
        tool.build_manifest(dist, "v26.12.01")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(tool.ToolError, match="No installers"):
        tool.build_manifest(empty, "v26.12.01")
    with pytest.raises(tool.ToolError, match="Not a release tag"):
        tool.build_manifest(dist, "26.12.01")


def test_sign_cli_output_verifies_in_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = signing_tool()
    tool.keygen(tmp_path / "keys", "pw", **FAST)
    manifest = tmp_path / "update-manifest.json"
    manifest.write_bytes(tool.build_manifest(_dist(tmp_path), "v26.12.01"))
    monkeypatch.setenv("UPDATE_SIGNING_KEY", (tmp_path / "keys" / "main.key").read_text())
    monkeypatch.setenv("UPDATE_SIGNING_KEY_PASSWORD", "pw")
    sig = tmp_path / "update-manifest.json.minisig"
    rc = tool.main(["sign", "--file", str(manifest), "--tag", "v26.12.01", "--out", str(sig)])
    assert rc == 0
    pub = (tmp_path / "keys" / "main.pub").read_text().splitlines()[1]
    accepted = verify_manifest(
        manifest.read_bytes(),
        sig.read_text(),
        release_tag="v26.12.01",
        current_code=code("26.11.02"),
        highest_seen_code=0,
        keys=[minisign.parse_public_key(pub)],
    )
    assert accepted.tag == "v26.12.01"
    assert tool.verify(manifest.read_bytes(), sig.read_text(), "v26.12.01", [pub])
    with pytest.raises(tool.ToolError, match="does not describe"):
        tool.verify(manifest.read_bytes(), sig.read_text(), "v26.12.02", [pub])


def test_sign_cli_without_secret_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = signing_tool()
    monkeypatch.delenv("UPDATE_SIGNING_KEY", raising=False)
    (tmp_path / "m.json").write_text("{}")
    rc = tool.main(
        [
            "sign",
            "--file",
            str(tmp_path / "m.json"),
            "--tag",
            "v26.12.01",
            "--out",
            str(tmp_path / "s"),
        ]
    )
    assert rc == 1
    assert not (tmp_path / "s").exists()


def test_verify_fails_closed_while_keys_are_placeholders(tmp_path: Path) -> None:
    from searchmob_desktop import update_keys

    if not all(update_keys.is_placeholder(v) for _n, v in update_keys.UPDATE_PUBLIC_KEYS):
        pytest.skip("real public keys are compiled in")
    tool = signing_tool()
    key = tool.generate_key()
    data = tool.build_manifest(_dist(tmp_path), "v26.12.01")
    sig = tool.sign_bytes(key, data, "x")
    with pytest.raises(tool.ToolError, match="placeholders"):
        tool.verify(data, sig, "v26.12.01")


def test_scrypt_params_match_libsodium_for_minisign_defaults() -> None:
    tool = signing_tool()
    assert tool._scrypt_params(tool.OPSLIMIT_SENSITIVE, tool.MEMLIMIT_SENSITIVE) == (1 << 20, 8, 1)


@pytest.mark.parametrize("marker", [".git", ".stfolder", ".dropbox"])
def test_keygen_refuses_git_work_trees_and_synced_folders(tmp_path: Path, marker: str) -> None:
    tool = signing_tool()
    project = tmp_path / "project"
    project.mkdir()
    (project / marker).mkdir()
    with pytest.raises(tool.ToolError, match="Refusing"):
        tool.keygen(project / "keys", None, **FAST)
    assert not (project / "keys").exists()


@pytest.mark.parametrize("name", ["Dropbox", "OneDrive - Contoso", "Nextcloud", "Google Drive"])
def test_keygen_refuses_folders_named_like_sync_clients(tmp_path: Path, name: str) -> None:
    tool = signing_tool()
    with pytest.raises(tool.ToolError, match="synced folder"):
        tool.keygen(tmp_path / name / "keys", None, **FAST)


def test_non_ed25519_minisign_keys_are_refused_clearly() -> None:
    import base64

    tool = signing_tool()
    # Shape of a secret key with another algorithm id (for example a minisign 2 SLH-DSA key).
    blob = b"S2" + tool.KDF_NONE + tool.CKSUM_ALG + bytes(152)
    text = "untrusted comment: x\n" + base64.b64encode(blob).decode() + "\n"
    with pytest.raises(tool.ToolError, match="Ed25519"):
        tool.decode_secret_key(text, None)


# --- interoperability with the real minisign program ----------------------------------------
#
# Runs against `minisign` on PATH and every program listed (os.pathsep-separated) in
# $SEARCHMOB_MINISIGN; CI sets that to hash-checked downloads of minisign 0.12 and 2.0.1.


def _minisign_programs() -> list[str]:
    import os
    import shutil

    found = [p for p in os.environ.get("SEARCHMOB_MINISIGN", "").split(os.pathsep) if p]
    on_path = shutil.which("minisign")
    if on_path is not None:
        found.append(on_path)
    return list(dict.fromkeys(found))


_PROGRAMS = _minisign_programs()
minisign_programs = pytest.mark.parametrize(
    "exe",
    _PROGRAMS or [pytest.param("", marks=pytest.mark.skip(reason="minisign is not installed"))],
)


def _run(exe: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [exe, *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _pub(tool: Any, key: Any) -> minisign.PublicKey:
    return minisign.parse_public_key(tool.encode_public_key(key.key_id, key.public))


@minisign_programs
def test_real_minisign_verifies_our_signature(tmp_path: Path, exe: str) -> None:
    tool = signing_tool()
    key = tool.generate_key()
    message = tmp_path / "update-manifest.json"
    message.write_bytes(b'{"x": 1}\n')
    sig = tmp_path / "update-manifest.json.minisig"
    sig.write_text(tool.sign_bytes(key, message.read_bytes(), "searchmob-desktop test"))
    pub = tool.encode_public_key(key.key_id, key.public)
    result = _run(exe, "-V", "-P", pub, "-m", str(message), "-x", str(sig))
    assert result.returncode == 0, result.stderr


@minisign_programs
def test_app_verifies_a_real_minisign_signature(tmp_path: Path, exe: str) -> None:
    tool = signing_tool()
    key = tool.generate_key()
    secret = tmp_path / "test.key"
    secret.write_text(tool.encode_secret_key(key, None, **FAST))
    message = tmp_path / "update-manifest.json"
    message.write_bytes(b'{"x": 2}\n')
    sig = tmp_path / "out.minisig"
    result = _run(exe, "-S", "-s", str(secret), "-m", str(message), "-x", str(sig), "-t", "interop")
    assert result.returncode == 0, result.stderr
    verified = minisign.verify(message.read_bytes(), sig.read_text(), [_pub(tool, key)])
    assert verified.trusted_comment == "interop"


@minisign_programs
def test_real_minisign_signs_with_our_encrypted_key(tmp_path: Path, exe: str) -> None:
    tool = signing_tool()
    key = tool.generate_key()
    secret = tmp_path / "ours.key"
    secret.write_text(tool.encode_secret_key(key, "correct horse", **FAST))
    message = tmp_path / "m.json"
    message.write_bytes(b'{"a": 1}\n')
    sig = tmp_path / "a.minisig"
    result = _run(
        exe, "-S", "-s", str(secret), "-m", str(message), "-x", str(sig), stdin="correct horse\n"
    )
    assert result.returncode == 0, result.stderr
    minisign.verify(message.read_bytes(), sig.read_text(), [_pub(tool, key)])


@minisign_programs
def test_keys_made_by_real_minisign(tmp_path: Path, exe: str) -> None:
    """An Ed25519 key from `minisign -G` (0.x) or `-G -E` (2.x) signs here; others are refused.

    minisign 2 makes SLH-DSA keys by default: the tool and the app must refuse those clearly.
    """
    import base64

    tool = signing_tool()
    message = tmp_path / "m.json"
    message.write_bytes(b'{"a": 1}\n')
    for extra in (["-E"], []):
        folder = tmp_path / ("gen" + "".join(extra))
        folder.mkdir()
        made = _run(
            exe, "-G", "-W", *extra, "-p", str(folder / "k.pub"), "-s", str(folder / "k.key")
        )
        if made.returncode != 0:
            assert extra == ["-E"], made.stderr  # 0.x has no -E; plain -G must work everywhere
            continue
        text = (folder / "k.key").read_text()
        blob = base64.b64decode(text.strip().splitlines()[-1])
        pub_text = (folder / "k.pub").read_text()
        if blob[:2] != b"Ed":
            with pytest.raises(tool.ToolError, match="Ed25519"):
                tool.decode_secret_key(text, None)
            with pytest.raises(minisign.MinisignError):
                minisign.parse_public_key(pub_text)
            continue
        secret = tool.decode_secret_key(text, None)
        sig = tmp_path / "b.minisig"
        sig.write_text(tool.sign_bytes(secret, message.read_bytes(), "tc"))
        checked = _run(exe, "-V", "-p", str(folder / "k.pub"), "-m", str(message), "-x", str(sig))
        assert checked.returncode == 0, checked.stderr
        minisign.verify(
            message.read_bytes(), sig.read_text(), [minisign.parse_public_key(pub_text)]
        )


@minisign_programs
def test_app_refuses_legacy_minisign_signatures(tmp_path: Path, exe: str) -> None:
    tool = signing_tool()
    key = tool.generate_key()
    secret = tmp_path / "k.key"
    secret.write_text(tool.encode_secret_key(key, None, **FAST))
    message = tmp_path / "m.json"
    message.write_bytes(b'{"a": 1}\n')
    sig = tmp_path / "l.minisig"
    made = _run(exe, "-S", "-l", "-s", str(secret), "-m", str(message), "-x", str(sig))
    if made.returncode != 0:
        pytest.skip("this minisign cannot make legacy signatures")
    with pytest.raises(minisign.MinisignError):
        minisign.verify(message.read_bytes(), sig.read_text(), [_pub(tool, key)])


# --- review follow-ups: what sign and verify accept ----------------------------------------


def _manifest_dict(tmp_path: Path) -> dict[str, object]:
    tool = signing_tool()
    data: dict[str, object] = json.loads(tool.build_manifest(_dist(tmp_path), "v26.12.01"))
    return data


@pytest.mark.parametrize(
    "change",
    [
        {"tag": "v26.12.02"},
        {"version": "26.12.02"},
        {"app": "other-app"},
        {"schema": 2},
        {"assets": []},
        {"drop": ".rpm"},
        {"dup": ".msi"},
        {"extra": "SearchMob-26.12.01.exe"},
        {"extra": "SearchMob_Desktop-26.12.01-x86_64.flatpak"},
    ],
)
def test_sign_refuses_a_manifest_for_anything_but_this_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    tool = signing_tool()
    data = _manifest_dict(tmp_path)
    assets = list(data["assets"])  # type: ignore[call-overload]
    if "drop" in change:
        assets = [a for a in assets if not a["name"].endswith(change["drop"])]
    elif "dup" in change:
        assets.append(next(a for a in assets if a["name"].endswith(change["dup"])))
    elif "extra" in change:
        assets.append({"name": change["extra"], "size": 1, "sha256": "0" * 64})
    else:
        data.update(change)
    if "assets" not in change:
        data["assets"] = assets
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps(data))
    key = tool.generate_key()
    monkeypatch.setenv("UPDATE_SIGNING_KEY", tool.encode_secret_key(key, None, **FAST))
    sig = tmp_path / "m.json.minisig"
    rc = tool.main(["sign", "--file", str(manifest), "--tag", "v26.12.01", "--out", str(sig)])
    assert rc == 1
    assert not sig.exists()


def test_verify_dist_checks_installer_hashes(tmp_path: Path) -> None:
    tool = signing_tool()
    dist = _dist(tmp_path)
    data = tool.build_manifest(dist, "v26.12.01")
    tool.check_dist(data, "v26.12.01", dist)
    (dist / "SearchMob.Desktop-26.12.01.msi").write_bytes(b"MSI")  # same size, other bytes
    with pytest.raises(tool.ToolError, match="SHA-256"):
        tool.check_dist(data, "v26.12.01", dist)
    (dist / "SearchMob.Desktop-26.12.01.msi").write_bytes(b"msi")
    (dist / "SearchMob.Desktop-26.12.01.msi").rename(dist / "Other-26.12.01.msi")
    with pytest.raises(tool.ToolError, match="do not match the manifest"):
        tool.check_dist(data, "v26.12.01", dist)


def test_verify_cli_with_dist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tool = signing_tool()
    dist = _dist(tmp_path)
    data = tool.build_manifest(dist, "v26.12.01")
    key = tool.generate_key()
    pub = tool.encode_public_key(key.key_id, key.public)
    sig = tool.sign_bytes(key, data, "x")
    assert tool.verify(data, sig, "v26.12.01", [pub])
    (dist / "searchmob-desktop_26.12.01-1_amd64.deb").write_bytes(b"DEB")
    with pytest.raises(tool.ToolError):
        tool.check_dist(data, "v26.12.01", dist)


def test_rc_manifests_are_never_accepted_by_the_app(tmp_path: Path) -> None:
    """rc tags are signed (to test the pipeline) but the app refuses a suffixed tag."""
    from searchmob_desktop.update_manifest import ManifestError

    tool = signing_tool()
    data = tool.build_manifest(_dist(tmp_path), "v26.12.01-rc.1")
    with pytest.raises(ManifestError):
        parse_manifest(data)


def test_keygen_uses_separate_passwords(tmp_path: Path) -> None:
    tool = signing_tool()
    out = tmp_path / "k"
    tool.keygen(out, "main-pw", backup_password="backup-pw", **FAST)
    tool.decode_secret_key((out / "main.key").read_text(), "main-pw")
    tool.decode_secret_key((out / "backup.key").read_text(), "backup-pw")
    with pytest.raises(tool.ToolError):
        tool.decode_secret_key((out / "backup.key").read_text(), "main-pw")
    with pytest.raises(tool.ToolError, match="different password"):
        tool.keygen(tmp_path / "k2", "same", backup_password="same", **FAST)


def test_keygen_cli_asks_for_two_passwords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import getpass

    tool = signing_tool()
    answers = iter(["main-pw", "main-pw", "backup-pw", "backup-pw"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))
    captured: dict[str, object] = {}
    real = tool.keygen

    def spy(out: Path, password: str | None, **kw: object) -> dict[str, str]:
        captured.update(password=password, **kw)
        return real(out, password, **kw, **FAST)  # type: ignore[arg-type]

    monkeypatch.setattr(tool, "keygen", spy)
    assert tool.main(["keygen", "--out", str(tmp_path / "k")]) == 0
    assert captured["password"] == "main-pw"
    assert captured["backup_password"] == "backup-pw"
    assert "backup-pw" not in capsys.readouterr().out


def test_unencrypted_key_with_a_zero_checksum(tmp_path: Path) -> None:
    """minisign 0.12 writes unencrypted keys with a zero checksum: accept only a matching pair."""
    import base64

    tool = signing_tool()
    key = tool.generate_key()
    blob = bytearray(base64.b64decode(tool.encode_secret_key(key, None, **FAST).split("\n")[1]))
    blob[54 + 72 :] = bytes(32)
    text = "untrusted comment: x\n" + base64.b64encode(bytes(blob)).decode() + "\n"
    assert tool.decode_secret_key(text, None) == key
    blob[54 + 40] ^= 1  # damage the public key
    damaged = "untrusted comment: x\n" + base64.b64encode(bytes(blob)).decode() + "\n"
    with pytest.raises(tool.ToolError, match="damaged"):
        tool.decode_secret_key(damaged, None)
