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
    # Automatic installs are off by default; these tests exercise them, so opt in unless told.
    prefs.setdefault("update_auto_install", True)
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


def test_automatic_installs_are_off_by_default(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonPreferencesStore(path=tmp_path / "default.json")
    assert store.load().update_auto_install is False
    window = _window(tmp_path, update_auto_install=store.load().update_auto_install)
    window._install_info = AUTO_MAC
    calls = _recorder(window, monkeypatch)
    window._maybe_auto_prepare(_info())
    assert calls == []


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


# --- review follow-ups: settings changes, failures, focus, LAN, quitting ----------------------


def _quiet(window: MainWindow) -> None:
    window._last_input_ms = int(time.monotonic() * 1000) - IDLE_QUIET_MS - 1


@pytest.mark.parametrize(
    "change", [{"update_auto_install": False}, {"update_check_enabled": False}]
)
def test_staged_update_is_dropped_when_switched_off(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, bool]
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    prepared = window._prepared_update
    assert prepared is not None
    store = window._prefs_store
    store.save(replace(store.load(), **change))
    _quiet(window)
    window._on_update_idle_tick()
    assert events == []
    assert window._prepared_update is None
    assert not window._update_idle_timer.isActive()
    assert not prepared.workdir.exists()


def test_settings_toggle_stops_the_idle_timer(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    store = window._prefs_store
    store.save(replace(store.load(), update_auto_install=False))
    window._on_update_settings_changed()
    assert not window._update_idle_timer.isActive()
    assert window._prepared_update is None
    assert events == []


def test_restart_now_is_kept_when_prefs_change_after_the_click(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    try:
        window._busy_ops = 1
        window._on_update_clicked()
        store = window._prefs_store
        store.save(replace(store.load(), update_auto_install=False))
        window._busy_ops = 0
        window._on_update_idle_tick()
        assert events == ["apply", "quit"]
    finally:
        window._update_idle_timer.stop()


def _failing_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[MainWindow, list[str], list[object]]:
    from searchmob_desktop.gui import main_window as mw
    from searchmob_desktop.update_install import UpdateInstallError

    window = _window(
        tmp_path,
        pending_update_version=_newer().formatted(),
        pending_update_url="https://example.test/r/newer",
    )
    opened: list[str] = []
    boxes: list[object] = []

    def boom(_self: MainWindow, prepared: PreparedUpdate) -> None:
        raise UpdateInstallError("Could not start the installer.")

    monkeypatch.setattr(MainWindow, "_apply_update", boom)
    monkeypatch.setattr(MainWindow, "_quit_for_update", lambda _self: None)
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    monkeypatch.setattr(mw.QMessageBox, "warning", lambda *a, **k: boxes.append(a[1:]))
    return window, opened, boxes


def test_automatic_apply_failure_records_it_and_only_shows_the_banner(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, opened, boxes = _failing_window(tmp_path, monkeypatch)
    window._on_update_ready(_prepared(tmp_path), interactive=False)
    _quiet(window)
    window._on_update_idle_tick()
    prefs = window._prefs_store.load()
    assert boxes == [] and opened == []
    assert prefs.update_failed_version == _newer().formatted()
    assert prefs.update_attempted_version == ""
    assert window._prepared_update is None
    assert "could not be installed" in window._update_label.text()
    # The same version is never prepared automatically again; a click opens the download page.
    window._install_info = AUTO_MAC
    calls = _recorder(window, monkeypatch)
    window._maybe_auto_prepare(_info())
    assert calls == []
    window._on_update_clicked()
    assert opened == ["https://example.test/r/newer"]
    # A newer release found later is offered normally again.
    window._surface_update("99.12.01", "https://example.test/r/newest", notify=False)
    assert "could not be installed" not in window._update_label.text()


def test_interactive_apply_failure_explains_and_opens_the_page(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, opened, boxes = _failing_window(tmp_path, monkeypatch)
    window._on_update_ready(_prepared(tmp_path), interactive=True)
    assert len(boxes) == 1
    assert opened == ["https://example.test/r/newer"]
    assert window._prefs_store.load().update_failed_version == _newer().formatted()


def test_automatic_restart_waits_while_the_window_is_in_use(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, events = _ready_window(tmp_path, monkeypatch)
    try:
        monkeypatch.setattr(MainWindow, "_window_in_use", lambda _self: True)
        _quiet(window)
        window._on_update_idle_tick()
        assert events == []
        window._on_update_clicked()  # Restart now: the user is right there and asked
        assert events == ["apply", "quit"]
    finally:
        window._update_idle_timer.stop()


def test_served_requests_postpone_a_restart_only_for_so_long(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from searchmob_desktop.update_install import SERVED_POSTPONE_CAP_MS

    window, events = _ready_window(tmp_path, monkeypatch)
    activity.begin()
    try:
        _quiet(window)
        window._on_update_idle_tick()
        assert events == []
        window._served_busy_since = int(time.monotonic() * 1000) - SERVED_POSTPONE_CAP_MS - 1
        window._on_update_idle_tick()
        assert events == ["apply", "quit"]
    finally:
        activity.end()
        window._update_idle_timer.stop()


def test_automatic_restart_relaunches_in_the_background(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from searchmob_desktop.gui import main_window as mw

    seen: list[bool] = []
    monkeypatch.setattr(mw, "apply_update", lambda prepared, *, background: seen.append(background))
    monkeypatch.setattr(MainWindow, "_quit_for_update", lambda _self: None)
    window = _window(tmp_path)
    window._on_update_ready(_prepared(tmp_path), interactive=False)
    _quiet(window)
    window._on_update_idle_tick()
    assert seen == [True]

    other = tmp_path / "other"
    other.mkdir()
    window2 = _window(other)
    window2._on_update_ready(_prepared(other), interactive=True)
    assert seen == [True, False]


def test_quitting_cancels_a_background_download(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from PySide6.QtCore import QCoreApplication

    from searchmob_desktop.gui import main_window as mw

    started: list[bool] = []

    async def slow_prepare(*_a: object, **_k: object) -> PreparedUpdate:
        started.append(True)
        await asyncio.sleep(30)
        raise AssertionError("not cancelled")

    monkeypatch.setattr(mw, "prepare_update", slow_prepare)
    window = _window(tmp_path)
    window._install_info = AUTO_MAC
    window._start_prepare(_info(), interactive=False)
    deadline = time.monotonic() + 5
    while not started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert started
    t0 = time.monotonic()
    window.cancel_background_work()
    while window._update_preparing and time.monotonic() - t0 < 5:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert not window._update_preparing
    assert time.monotonic() - t0 < 5
    assert window._busy_ops == 0
