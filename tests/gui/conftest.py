"""Shared GUI test setup.

Force Qt's offscreen platform before any `QApplication` is created so widget tests run on headless
CI (which has no display). The `qapp` fixture hands out a single process-wide application instance.
"""

from __future__ import annotations

import contextlib
import os
import sys

import pytest

# Must be set before the first QApplication is constructed anywhere in the process.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp() -> object:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _dispose_top_level_widgets():  # type: ignore[no-untyped-def]
    """Delete every top-level widget a test left behind, while the QApplication is still alive.

    Leaked windows otherwise stay connected to process-wide signals (the language bridge) and are
    torn down at an arbitrary later point, or after the QApplication at interpreter exit; both
    crash PySide (a segfault in a later test's language switch, or at exit).
    """
    yield
    if "PySide6.QtWidgets" not in sys.modules:
        return
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    for widget in QApplication.topLevelWidgets():
        if hasattr(widget, "_really_quit"):
            widget._really_quit = True
        for attr in ("_update_recheck_timer", "_update_idle_timer"):
            timer = getattr(widget, attr, None)
            if timer is not None:
                with contextlib.suppress(RuntimeError):
                    timer.stop()
        server = getattr(widget, "_server", None)
        if server is not None:
            with contextlib.suppress(Exception):
                server.stop()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
