"""tools/update_signing.py: keygen, minisign key files, manifest, sign and verify."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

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


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "SearchMob.Desktop-26.12.01.msi").write_bytes(b"msi")
    (dist / "searchmob-desktop_26.12.01-1_amd64.deb").write_bytes(b"deb")
    (dist / "SHA256SUMS").write_text("ignored\n")
    return dist


def test_manifest_is_what_the_app_parses(tmp_path: Path) -> None:
    tool = signing_tool()
    data = tool.build_manifest(_dist(tmp_path), "v26.12.01")
    manifest = parse_manifest(data)
    assert manifest.tag == "v26.12.01"
    assert sorted(a.name for a in manifest.assets) == [
        "SearchMob.Desktop-26.12.01.msi",
        "searchmob-desktop_26.12.01-1_amd64.deb",
    ]
    assert json.loads(data)["version"] == "26.12.01"


def test_manifest_refuses_unsanitized_names_and_empty_dist(tmp_path: Path) -> None:
    tool = signing_tool()
    dist = _dist(tmp_path)
    (dist / "bad name.rpm").write_bytes(b"x")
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


# --- interoperability with the real minisign program (runs where it is installed) ----------


def _minisign() -> str:
    import shutil

    path = shutil.which("minisign")
    if path is None:
        pytest.skip("minisign is not installed")
    return path


def test_real_minisign_verifies_our_signature(tmp_path: Path) -> None:
    import subprocess

    exe = _minisign()
    tool = signing_tool()
    key = tool.generate_key()
    message = tmp_path / "update-manifest.json"
    message.write_bytes(b'{"x": 1}\n')
    sig = tmp_path / "update-manifest.json.minisig"
    sig.write_text(tool.sign_bytes(key, message.read_bytes(), "searchmob-desktop test"))
    pub = tool.encode_public_key(key.key_id, key.public)
    result = subprocess.run(
        [exe, "-V", "-P", pub, "-m", str(message), "-x", str(sig)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_app_verifies_a_real_minisign_signature(tmp_path: Path) -> None:
    import subprocess

    exe = _minisign()
    tool = signing_tool()
    key = tool.generate_key()
    secret = tmp_path / "test.key"
    secret.write_text(tool.encode_secret_key(key, None, **FAST))
    message = tmp_path / "update-manifest.json"
    message.write_bytes(b'{"x": 2}\n')
    sig = tmp_path / "out.minisig"
    result = subprocess.run(
        [exe, "-S", "-s", str(secret), "-m", str(message), "-x", str(sig), "-t", "interop"],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    pub = minisign.parse_public_key(tool.encode_public_key(key.key_id, key.public))
    verified = minisign.verify(message.read_bytes(), sig.read_text(), [pub])
    assert verified.trusted_comment == "interop"
