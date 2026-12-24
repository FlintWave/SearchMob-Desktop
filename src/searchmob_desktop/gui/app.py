"""GUI entry point. `run_gui()` builds a `QApplication`, applies the theme, runs the event loop.

Imports of `PySide6` are deferred to `run_gui()` so a headless caller can import the GUI module
without paying for Qt initialization. This is what the CLI's `gui` subcommand calls into.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from searchmob_desktop.prefs import JsonPreferencesStore

if TYPE_CHECKING:
    from PySide6.QtCore import QLockFile


def run_gui(argv: list[str] | None = None) -> int:
    """Launch the GUI event loop.

    Returns the `QApplication.exec` exit code so callers can `sys.exit(run_gui())`.
    """
    # Defer the PySide6 import so `import searchmob_desktop.gui` is cheap and headless-safe.
    from PySide6.QtWidgets import QApplication

    from searchmob_desktop.gui.language import apply_language, initial_locale
    from searchmob_desktop.gui.main_window import MainWindow
    from searchmob_desktop.gui.theme import apply_theme

    args = list(sys.argv if argv is None else argv)
    # `QApplication` mutates its argv; pass a copy so we do not surprise the caller.
    app = QApplication.instance()
    if app is None:
        app = QApplication(args)
    # If there is already a running QApplication (e.g. tests), reuse it but still apply theme.
    prefs_store = JsonPreferencesStore()
    prefs = prefs_store.load()
    # Apply the UI language before building any widget so the first paint is already localized (and
    # the layout direction is set for right-to-left languages). Empty pref => follow the OS locale.
    apply_language(app, initial_locale(prefs.language))  # type: ignore[arg-type]
    apply_theme(
        app,  # type: ignore[arg-type]
        prefs.theme,
        prefs.light_theme,
        prefs.dark_theme,
        prefs.font_point_size,
    )

    # One copy at a time, and none while an update helper is installing (it would run old files
    # or fight the installer).
    from searchmob_desktop.update_install import update_in_progress, update_marker_path

    updating = update_in_progress()
    instance_lock = None if updating else acquire_instance_lock(update_marker_path().parent)
    if instance_lock is None:
        _tell_already_running(updating)
        return 0

    window = MainWindow(prefs_store=prefs_store)
    # Cancel background update work when the app quits so the process exits promptly.
    app.aboutToQuit.connect(window.cancel_background_work)
    window.show()
    # Start the local server on launch so SearchMob is immediately reachable (and usable as the
    # browser's search engine) without the user starting it by hand. Fail-soft: a bind error is
    # reported through the window's serverError handler, not raised here.
    window.start_server()
    try:
        return int(app.exec())
    finally:
        instance_lock.unlock()


def acquire_instance_lock(folder: Path) -> QLockFile | None:
    """Take the single-instance lock in `folder`, or None if another live copy holds it.

    QLockFile records the holder's process id and host. With a stale time of 0 a lock counts as
    stale only when that process is gone, so a crashed copy never locks the user out, while a
    running one (however long it has run) keeps the lock.
    """
    from PySide6.QtCore import QLockFile

    folder.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(folder / "searchmob-desktop.lock"))
    lock.setStaleLockTime(0)
    return lock if lock.tryLock(200) else None


def _tell_already_running(updating: bool) -> None:
    from PySide6.QtWidgets import QMessageBox

    from searchmob_desktop.i18n import tr

    if updating:
        text = tr("SearchMob Desktop is installing an update. Try again in a minute.")
    else:
        text = tr("SearchMob Desktop is already running. Look for it in the tray or taskbar.")
    QMessageBox.information(None, "SearchMob Desktop", text)
