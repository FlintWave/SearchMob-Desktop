"""GUI: automatic verified updates obey the off switch, the install method and the idle rule."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("PySide6")

from searchmob_desktop.data.history import InMemoryHistoryStore
from searchmob_desktop.gui.main_window import MainWindow
from searchmob_desktop.gui.onboarding_dialog import ONBOARDING_VERSION
from searchmob_desktop.prefs import JsonPreferencesStore
from searchmob_desktop.server import activity
from searchmob_desktop.update import UpdateInfo, VersionTag
from searchmob_desktop.update_install import (
    IDLE_QUIET_MS,
    Installation,
    InstallKind,
    Method,
    PreparedUpdate,
)
from searchmob_desktop.update_manifest import parse_manifest
from tests.update.support import manifest_bytes


def _newer() -> VersionTag:
    code = MainWindow._current_version_code()
    return VersionTag(code // 10000, (code // 100) % 100, (code % 100) + 1)


def _window(tmp_path: Path, **prefs: Any) -> MainWindow:
    store = JsonPreferencesStore(path=tmp_path / "prefs.json")
    store.save(
        replace(
            store.load(),
            onboarding_completed=True,
            onboarding_version=ONBOARDING_VERSION,
            last_update_check_ms=int(time.time() * 1000),
            **prefs,
        )
    )
    return MainWindow(prefs_store=store, history_store=InMemoryHistoryStore())


def _info() -> UpdateInfo:
    v = _newer()
    return UpdateInfo(
        latest_version=v, release_url="https://example.test/r", tag=f"v{v.formatted()}"
    )


AUTO_MAC = Installation(InstallKind.MACOS_APP, Method.AUTO, root=Path("/Applications/S.app"))


def _recorder(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []
    # Patch the class, not the instance: undoing an instance patch stores a bound method on the
    # window, a reference cycle that leaves the window to the cyclic GC (unsafe for Qt objects).
    monkeypatch.setattr(
        MainWindow, "_start_prepare", lambda _self, info, interactive: calls.append(info)
    )
    return calls


@pytest.mark.parametrize(
    "prefs,installation,expected",
    [
        ({}, AUTO_MAC, 1),
        ({"update_auto_install": False}, AUTO_MAC, 0),
        ({"update_check_enabled": False}, AUTO_MAC, 0),
        ({}, Installation(InstallKind.FLATPAK, Method.LINK), 0),
        ({}, Installation(InstallKind.LINUX_DEB, Method.HANDOFF), 0),
    ],
)
def test_auto_prepare_respects_switches_and_install_method(
    qapp: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prefs: dict[str, Any],
    installation: Installation,
    expected: int,
) -> None:
    window = _window(tmp_path, **prefs)
    window._install_info = installation
    calls = _recorder(window, monkeypatch)
    window._maybe_auto_prepare(_info())
    assert len(calls) == expected


def test_auto_prepare_skips_a_version_that_failed_before(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(tmp_path, update_failed_version=_newer().formatted())
    window._install_info = AUTO_MAC
    calls = _recorder(window, monkeypatch)
    window._maybe_auto_prepare(_info())
    assert calls == []


def test_startup_records_an_attempt_that_did_not_take(qapp: object, tmp_path: Path) -> None:
    version = _newer().formatted()
    window = _window(tmp_path, update_attempted_version=version)
    saved = window._prefs_store.load()
    assert saved.update_attempted_version == ""
    assert saved.update_failed_version == version


def _prepared(tmp_path: Path) -> PreparedUpdate:
    v = _newer()
    manifest = parse_manifest(manifest_bytes(f"v{v.formatted()}", {"S.dmg": b"x"}))
    work = tmp_path / "work"
    work.mkdir()
    return PreparedUpdate(
        manifest=manifest,
        installation=AUTO_MAC,
        workdir=work,
        file=work / "S.dmg",
        staged_app=work / "n.app",
        staging_dir=work / "s",
    )


def _ready_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[MainWindow, list[str]]:
    window = _window(tmp_path)
    events: list[str] = []
    monkeypatch.setattr(MainWindow, "_apply_update", lambda _self, prepared: events.append("apply"))
    monkeypatch.setattr(MainWindow, "_quit_for_update", lambda _self: events.append("quit"))
    window._on_update_ready(_prepared(tmp_path), interactive=False)
    return window, events


def test_ready_update_raises_rollback_floor_and_offers_restart(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    try:
        assert window._prefs_store.load().update_highest_seen_code == _newer().to_version_code()
        assert window._update_btn.text() == "Restart now"
        assert window._update_idle_timer.isActive()
        assert events == []  # not interactive, so nothing is applied yet
    finally:
        window._update_idle_timer.stop()


def test_restart_waits_for_idle(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    try:
        quiet_since = int(time.monotonic() * 1000) - IDLE_QUIET_MS - 1

        window._last_input_ms = quiet_since
        window._busy_ops = 1
        window._on_update_idle_tick()
        assert events == []

        window._busy_ops = 0
        activity.begin()
        try:
            window._on_update_idle_tick()
        finally:
            activity.end()
        assert events == []

        window._last_input_ms = int(time.monotonic() * 1000)
        window._on_update_idle_tick()
        assert events == []

        window._last_input_ms = quiet_since
        window._on_update_idle_tick()
        assert events == ["apply", "quit"]
        assert window._prefs_store.load().update_attempted_version == _newer().formatted()
    finally:
        window._update_idle_timer.stop()


def test_restart_now_skips_only_the_quiet_period(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    try:
        window._busy_ops = 1
        window._on_update_clicked()
        assert events == []
        window._busy_ops = 0
        window._on_update_idle_tick()  # Restart now was requested: no quiet period needed
        assert events == ["apply", "quit"]
    finally:
        window._update_idle_timer.stop()


def test_link_installs_open_the_release_page(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from searchmob_desktop.gui import main_window as mw

    opened: list[str] = []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window = _window(
        tmp_path,
        pending_update_version=_newer().formatted(),
        pending_update_url="https://example.test/r/newer",
    )
    window._install_info = Installation(InstallKind.FLATPAK, Method.LINK)
    calls = _recorder(window, monkeypatch)
    window._on_update_clicked()
    assert opened == ["https://example.test/r/newer"]
    assert calls == []
