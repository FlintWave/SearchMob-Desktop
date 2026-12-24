"""The hash-locked dependency files the release builds installers from (tools/lock_bundle.py)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from tests.update.support import REPO_ROOT, load_tool

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", re.M)


def _name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _pins(path: Path) -> dict[str, str]:
    return {_name(m.group(1)): m.group(2) for m in _PIN.finditer(path.read_text("utf-8"))}


def _config() -> dict[str, object]:
    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


TOOL = load_tool("lock_bundle")


@pytest.mark.parametrize("target", TOOL.TARGETS, ids=lambda t: t.name)
def test_every_bundle_requirement_is_locked_with_hashes(target: object) -> None:
    lock = REPO_ROOT / "requirements" / "bundle" / f"{target.name}.txt"  # type: ignore[attr-defined]
    text = lock.read_text("utf-8")
    pins = _pins(lock)
    wanted = {_name(r) for r in TOOL.requirements_for(target, _config())}
    assert wanted <= set(pins), f"not locked: {sorted(wanted - set(pins))}"
    # Each pinned block carries at least one hash, and none carries an environment marker (pip
    # download would evaluate it against the CI runner, not the target).
    blocks = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 2)[2])
    for block in blocks:
        if not block.strip():
            continue
        assert "--hash=sha256:" in block, block.splitlines()[0]
        assert ";" not in block.splitlines()[0], block.splitlines()[0]


def test_locks_respect_the_runtime_pins() -> None:
    runtime = _pins(REPO_ROOT / "requirements.lock")
    for target in TOOL.TARGETS:
        pins = _pins(REPO_ROOT / "requirements" / "bundle" / f"{target.name}.txt")
        for name, version in pins.items():
            if name in runtime:
                assert version == runtime[name], (target.name, name)


def test_build_tools_lock_pins_pip_and_briefcase() -> None:
    pins = _pins(REPO_ROOT / "requirements" / "build-tools.txt")
    for pin in TOOL.BUILD_TOOL_PINS:
        name, version = pin.split("==")
        assert pins[_name(name)] == version
    assert "--hash=sha256:" in (REPO_ROOT / "requirements" / "build-tools.txt").read_text()


def test_wheelhouse_downloads_are_hash_checked_and_binary_only(tmp_path: Path) -> None:
    for target in TOOL.TARGETS:
        commands = TOOL.wheelhouse_commands(target, tmp_path, "python")
        assert commands
        for command in commands:
            assert command[:4] == ["python", "-m", "pip", "download"]
            for flag in ("--require-hashes", "--no-deps", "--only-binary"):
                assert flag in command
            assert command[command.index("--python-version") + 1] == target.python
    linux = TOOL.wheel_platforms(TOOL.target_named("ubuntu-24.04"))
    assert linux[0][0] == "manylinux_2_39_x86_64" and "manylinux_2_17_x86_64" in linux[0]
    assert len(TOOL.wheel_platforms(TOOL.target_named("macos"))) == 2


def test_macos_lock_matches_the_minimum_macos() -> None:
    app = _config()["tool"]["briefcase"]["app"]["searchmob_desktop"]  # type: ignore[index]
    assert app["macOS"]["min_os_version"] == "13.0"
    assert TOOL.wheel_platforms(TOOL.target_named("macos"))[0] == ["macosx_13_0_arm64"]
