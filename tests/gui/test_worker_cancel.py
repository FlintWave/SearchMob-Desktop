"""AsyncWorker.cancel: quitting must not wait for a background download to finish."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

REPO_SRC = Path(__file__).resolve().parents[2] / "src"

# A worker sleeping 30 s on the global pool, as an update download would; the app quits after
# 200 ms. Without the aboutToQuit -> cancel connection the process lives until the sleep ends.
CHILD = textwrap.dedent(
    """
    import asyncio, sys
    from PySide6.QtCore import QThreadPool, QTimer
    from PySide6.QtWidgets import QApplication
    from searchmob_desktop.gui.workers import AsyncWorker

    app = QApplication([])
    outcome = []

    async def slow():
        try:
            await asyncio.sleep(30)
        finally:
            print("cleanup ran", flush=True)

    worker = AsyncWorker(slow)
    worker.signals.failed.connect(outcome.append)
    worker.start(QThreadPool.globalInstance())
    app.aboutToQuit.connect(worker.cancel)
    QTimer.singleShot(200, app.quit)
    rc = app.exec()
    QThreadPool.globalInstance().waitForDone(10000)
    print("exited", flush=True)
    sys.exit(rc)
    """
)


def test_quitting_cancels_a_running_worker_promptly() -> None:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(REPO_SRC))
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-c", CHILD],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    assert "cleanup ran" in result.stdout and "exited" in result.stdout
    assert elapsed < 15, f"took {elapsed:.1f}s to exit"


def test_cancel_before_start_and_after_finish_is_harmless(qapp: object) -> None:
    import asyncio

    from PySide6.QtCore import QThreadPool

    from searchmob_desktop.gui.workers import AsyncWorker

    async def quick() -> int:
        await asyncio.sleep(0)
        return 1

    results: list[object] = []
    failures: list[str] = []
    early: AsyncWorker[int] = AsyncWorker(quick)
    early.signals.failed.connect(failures.append)
    early.cancel()
    early.run()  # run inline: cancelled before it began
    assert failures == ["cancelled"]

    late: AsyncWorker[int] = AsyncWorker(quick)
    late.signals.finished.connect(results.append)
    late.run()
    late.cancel()
    assert results == [1]
    assert QThreadPool.globalInstance() is not None
