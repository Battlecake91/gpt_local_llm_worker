"""Exercise the real PySide6 GUI constructor in the headless CI environment.

Previously the Python tests compiled all GUI code but did not instantiate
Window, so constructor regressions could leave no window on Windows.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


def test_gui_window_is_constructed_and_visible(tmp_path):
    pytest.importorskip("PySide6")
    hook_dir = tmp_path / "hook"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(textwrap.dedent("""
        from PySide6.QtWidgets import QApplication

        def inspected_exec(self):
            windows = [w for w in self.topLevelWidgets()
                       if w.isVisible() and w.objectName() == "chatTasksWindow"]
            if len(windows) != 1:
                raise RuntimeError("expected_one_visible_chat_gui")
            win = windows[0]
            if win.chats is None or win.overview is None or win.proposed_run is None:
                raise RuntimeError("missing_primary_gui_widgets")
            print("GUI_SMOKE_VISIBLE", flush=True)
            return 0

        QApplication.exec = inspected_exec
    """), encoding="utf-8")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["LOCALAPPDATA"] = str(tmp_path)
    # sitecustomize is imported before -m worker.chat_sync_gui.
    source = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join([str(hook_dir), source])
    command = [
        sys.executable, "-m", "worker.chat_sync_gui",
        "--extension-id", "a" * 32,
        "--bridge-config", str(tmp_path / "bridge.json"),
        "--db", str(tmp_path / "chats.sqlite"),
        "--ollama-profiles", str(tmp_path / "profiles.json"),
        "--port", "0",
    ]
    result = subprocess.run(command, env=env, capture_output=True, text=True,
                            timeout=20)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert "GUI_SMOKE_VISIBLE" in result.stdout
