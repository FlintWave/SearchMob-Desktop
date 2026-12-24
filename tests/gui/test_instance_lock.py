"""The single-instance lock: a second copy is refused, a crashed copy never locks the user out."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from searchmob_desktop.gui.app import acquire_instance_lock

REPO_SRC = Path(__file__).resolve().parents[2] / "src"


def test_second_copy_is_refused_while_the_first_runs(qapp: object, tmp_path: Path) -> None:
    first = acquire_instance_lock(tmp_path)
    assert first is not None
    try:
        assert acquire_instance_lock(tmp_path) is None
    finally:
        first.unlock()
    again = acquire_instance_lock(tmp_path)
    assert again is not None
    again.unlock()


def test_lock_left_by_a_crashed_copy_is_taken_over(qapp: object, tmp_path: Path) -> None:
    child = textwrap.dedent(
        f"""
        import os, signal, sys
        from pathlib import Path
        from searchmob_desktop.gui.app import acquire_instance_lock
        lock = acquire_instance_lock(Path({str(tmp_path)!r}))
        print("locked" if lock is not None else "refused", flush=True)
        os.kill(os.getpid(), signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
        """
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(REPO_SRC))
    result = subprocess.run(
        [sys.executable, "-c", child], capture_output=True, text=True, timeout=60, env=env
    )
    assert "locked" in result.stdout, result.stderr
    assert result.returncode != 0  # it really died without unlocking
    assert (tmp_path / "searchmob-desktop.lock").exists()
    lock = acquire_instance_lock(tmp_path)
    assert lock is not None
    lock.unlock()
