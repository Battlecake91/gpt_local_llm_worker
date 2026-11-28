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
            self.processEvents()
            win.refresh()
            if win.chats is None or win.overview is None or win.proposed_run is None:
                raise RuntimeError("missing_primary_gui_widgets")
            if win.chats.count() != 1 or win.task_list.count() != 1:
                raise RuntimeError("populated_chat_not_rendered")
            if "GitHub-Run wartet auf Freigabe" not in win.overview.text():
                raise RuntimeError("main_view_does_not_show_actionable_workflow_state")
            if not win.approve_run.isEnabled() or not win.approve_run.isVisible():
                raise RuntimeError("missing_explicit_approval_control")
            if not win.open_run_button.isVisible():
                raise RuntimeError("missing_github_open_button")
            if not win.next_action.text():
                raise RuntimeError("next_action_missing")
            trace = {key: label.text() for key, (_, label)
                     in win.provenance_rows.items()}
            if len(trace) != 5 or "Der Workflow läuft" not in trace["source"]:
                raise RuntimeError("assistant_message_source_missing")
            if "Ollama (mock-qwen)" not in trace["analysis"]:
                raise RuntimeError("model_decision_not_shown")
            if "46179364959" not in trace["selection"]:
                raise RuntimeError("workflow_source_not_shown")
            if "Noch keine Freigabe" not in trace["consent"]:
                raise RuntimeError("consent_state_not_shown")
            if "Kein durch diese Aufgabe" not in trace["outcome"]:
                raise RuntimeError("unapproved_run_misrepresented")
            if win.chats.currentRow() != 0:
                raise RuntimeError("chat_selection_missing")
            if win.history_toggle.isChecked():
                raise RuntimeError("history_should_be_collapsed")
            if len(win.all_chat_tasks) != 2 or win.task_list.count() != 1:
                raise RuntimeError("latest_task_should_be_only_default")
            win.history_toggle.setChecked(True)
            self.processEvents()
            if win.task_list.count() != 2:
                raise RuntimeError("history_does_not_reveal_old_tasks")
            win.history_toggle.setChecked(False)
            self.processEvents()
            if win.task_list.count() != 1:
                raise RuntimeError("history_does_not_collapse")
            if win.messages.toPlainText():
                raise RuntimeError("collapsed_chat_eagerly_rendered")
            win.chat_text_group.setChecked(True)
            self.processEvents()
            if "46179364959" not in win.messages.toPlainText():
                raise RuntimeError("expanded_chat_not_rendered")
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
    # Reproduce the user's actual case: the startup selection is populated,
    # not an empty database with all lists initially blank.
    from worker.chat_sync import ChatStore, ChatSnapshot
    from worker.chat_tasks import TaskLedger, identity
    from worker.chat_task_classifier import TaskDecision

    store = ChatStore(tmp_path / "chats.sqlite")
    store.put(ChatSnapshot.model_validate({
        "tab_id": 42, "conversation_id": "chat-live",
        "title": "GitHub CI Integration", "generating": False,
        "messages": [
            {"role": "user", "message_id": "user-1", "complete": True,
             "text": "Bitte prüfe den Run"},
            {"role": "assistant", "message_id": "assistant-1", "complete": True,
             "text": "Der Workflow läuft: https://github.com/"
                     "Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"},
        ],
    }))
    message = store.messages(42)[-1]
    ledger = TaskLedger(store)
    older = {"message_id": "old-assistant", "sha256": "0" * 64}
    assert ledger.begin(42, "chat-live", older)
    ledger.update(identity("chat-live", older), "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "Alter CI-Workflow", "Historischer Eintrag",
        "mock-qwen", False, None
    ))
    assert ledger.begin(42, "chat-live", message)
    task_id = identity("chat-live", message)
    ledger.update(task_id, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "GitHub Workflow überwachen", "Noch offen",
        "mock-qwen", False,
        "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"
    ))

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
