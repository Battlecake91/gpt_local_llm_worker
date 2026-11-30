"""Real Qt smoke test: chat -> selectable messages -> matching analysis/action."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from test_operator_hosts import fixture_key_and_fingerprint


@pytest.mark.parametrize("configured_target", [False, True])
def test_gui_chat_message_analysis_navigation(tmp_path, configured_target):
    pytest.importorskip("PySide6")
    hook_dir = tmp_path / "hook"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(textwrap.dedent("""
        import os
        from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QTextEdit

        def inspected_exec(self):
            windows = [w for w in self.topLevelWidgets()
                       if w.isVisible() and w.objectName() == "chatTasksWindow"]
            if len(windows) != 1:
                raise RuntimeError("expected_one_visible_chat_gui")
            win = windows[0]
            toasts = []

            class Tray:
                def showMessage(self, title, message, *_):
                    toasts.append((title, message))

                def hide(self):
                    pass

            win.tray = Tray()
            self.processEvents()
            win.refresh()
            if toasts != [("Chat · Hardware-Abnahme",
                           "Datei oder Foto hochladen\\nTypenschild hochladen")]:
                raise RuntimeError(f"notification_has_wrong_origin_or_input: {toasts!r}")
            if win.chats.count() != 2 or win.message_list.count() != 4:
                raise RuntimeError("chat_or_message_list_missing")
            if win.technical_group.isChecked() or win.advanced_github.isChecked():
                raise RuntimeError("optional_sections_should_start_closed")
            if not win.technical_content.isHidden() or not win.github_content.isHidden():
                raise RuntimeError("qt_optional_panel_contents_are_still_visible")
            if win.github_message.isVisible():
                raise RuntimeError("stale_manual_feedback_visible_at_start")
            if win.github_watch_button.isEnabled():
                raise RuntimeError("empty_github_url_should_not_be_submittable")
            win.technical_group.setChecked(True)
            self.processEvents()
            if not win.technical_content.isVisible():
                raise RuntimeError("diagnostic_contents_do_not_expand")
            win.technical_group.setChecked(False)
            self.processEvents()
            if not win.technical_content.isHidden():
                raise RuntimeError("diagnostic_contents_do_not_collapse")
            win.advanced_github.setChecked(True)
            self.processEvents()
            if not win.github_content.isVisible():
                raise RuntimeError("manual_github_contents_do_not_expand")
            win.advanced_github.setChecked(False)
            self.processEvents()
            if not win.github_content.isHidden():
                raise RuntimeError("manual_github_contents_do_not_collapse")
            if win.message_list.currentRow() != 3:
                raise RuntimeError("latest_message_not_selected_by_default")
            if "GitHub-Run wartet auf Freigabe" not in win.overview.text():
                raise RuntimeError("latest_message_analysis_missing")
            if "Klassifikation: DONE" in win.analysis_explanation.text():
                raise RuntimeError("technical_codes_in_primary_analysis")
            if "mock-qwen" not in win.analysis_source.text():
                raise RuntimeError("model_source_not_identified")
            if "GitHub: Freigabe erforderlich" not in win.message_list.item(3).text():
                raise RuntimeError("github_state_not_visible_in_message_list")
            if "Der Workflow läuft" not in win.messages.toPlainText():
                raise RuntimeError("selected_message_preview_missing")
            if not win.approve_run.isEnabled() or not win.approve_run.isVisible():
                raise RuntimeError("message_specific_github_approval_missing")
            if not win.open_run_button.isVisible():
                raise RuntimeError("message_specific_github_url_missing")
            if not win.auto_reply.isVisible() or win.auto_reply.isChecked() or win.send_reply.isVisible():
                raise RuntimeError("default_off_or_unverified_ci_suggestion")

            # Selecting an unrelated user message must clear the result.
            win.message_list.setCurrentRow(0)
            self.processEvents()
            if win.selected_task is not None or win.approve_run.isVisible():
                raise RuntimeError("stale_task_leaked_into_user_message")
            if "Benutzernachricht" not in win.overview.text():
                raise RuntimeError("user_message_not_distinguished")
            if "Bitte prüfe" not in win.messages.toPlainText():
                raise RuntimeError("wrong_user_message_preview")

            # Earlier assistant response has its OWN persisted task.
            win.message_list.setCurrentRow(1)
            self.processEvents()
            if "NAS-Status prüfen" != win.selected_task["title"]:
                raise RuntimeError("historical_assistant_task_not_retrieved")
            if "Befehl zur Prüfung" not in win.message_list.item(1).text():
                raise RuntimeError("history_message_status_not_plain_language")
            target = os.environ["WORKER_EXPECTED_REVIEW_TARGET"]
            review_lines = win.review_details.toPlainText().splitlines()
            if (not win.review_details.isVisible() or not review_lines
                    or review_lines[0] != f"Zielsystem — {target}"
                    or "shell · LOW · Bekannter lesender Befehl." not in review_lines
                    or "uptime" not in review_lines):
                raise RuntimeError(f"command_review_not_rendered: {review_lines!r}")
            if win.approve_run.isVisible() or not win.analyze_button.isVisible():
                raise RuntimeError("historical_answer_should_offer_manual_analysis")

            # Preserve manual message selection through background refresh.
            win.refresh()
            if win.message_list.currentRow() != 1:
                raise RuntimeError("refresh_destroyed_message_selection")

            # Switching chats must change the message set and clear any
            # link/action from the old conversation.
            win.chats.setCurrentRow(1)
            self.processEvents()
            if win.message_list.count() != 2:
                raise RuntimeError("switch_chat_did_not_change_message_set")
            if win.selected_task["action"] != "CONTINUE_REQUIRED" or win.approve_run.isVisible():
                raise RuntimeError("cross_chat_task_leak")
            if "Andere Unterhaltung" not in win.message_reference.text():
                raise RuntimeError("wrong_chat_selected")
            if win.auto_reply.isChecked() or win.send_reply.text() != "„Weiter“ senden":
                raise RuntimeError("expected_one_click_reply_while_opt_in_off")
            win.send_reply.click()
            if "nächsten Abgleich" not in win.outbound_status.text():
                raise RuntimeError("button_did_not_authorize_reply")
            win.auto_reply.click()
            if not win.auto_reply.isChecked():
                raise RuntimeError("opt_in_not_saved")
            win.chats.setCurrentRow(0)
            self.processEvents()
            if win.auto_reply.isChecked():
                raise RuntimeError("opt_in_leaked_between_chats")
            if win.message_list.count() != 4:
                raise RuntimeError("return_to_original_chat_failed")
            if win.message_list.currentRow() != 1:
                raise RuntimeError("return_to_chat_lost_message_selection")
            win.message_list.setCurrentRow(3)
            self.processEvents()
            if not win.analyze_button.isVisible():
                raise RuntimeError("latest_assistant_manual_analysis_missing")
            win.advanced_github.setChecked(True)
            self.processEvents()
            win.github_url.setText("https://github.com/test/repo/actions/runs/123")
            if not win.github_watch_button.isEnabled():
                raise RuntimeError("typed_url_does_not_enable_manual_monitor")
            win.set_github_feedback("Alter Fehler")
            win.github_url.clear()
            if win.github_message.isVisible() or win.github_watch_button.isEnabled():
                raise RuntimeError("manual_feedback_not_cleared_on_url_edit")
            if win.github_heading.isHidden():
                raise RuntimeError("github_section_hidden_for_linked_task")
            if win.pending_actions_button.text() != "Deine Aktion nötig (1)":
                raise RuntimeError("archived_action_missing_from_pending_badge")

            pending_checks = []

            def inspect_pending(dialog):
                detail = dialog.findChild(QTextEdit)
                if "Typenschild hochladen" not in detail.toPlainText():
                    raise RuntimeError("pending_dialog_has_no_required_input")
                button = next(button for button in dialog.findChildren(QPushButton)
                              if button.text() == "Als gelesen markieren")
                button.click()
                if button.isEnabled() or win.pending_actions_button.isEnabled():
                    raise RuntimeError("pending_action_not_acknowledged")
                pending_checks.append(True)
                return 0

            QDialog.exec = inspect_pending
            win.pending_actions_button.click()
            if not pending_checks:
                raise RuntimeError("pending_dialog_check_incomplete")
            print("GUI_MESSAGE_NAVIGATION_OK", flush=True)
            return 0

        QApplication.exec = inspected_exec
    """), encoding="utf-8")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["LOCALAPPDATA"] = str(tmp_path)
    env["WORKER_EXPECTED_REVIEW_TARGET"] = "lab" if configured_target else "ungeklärt"
    source = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join([str(hook_dir), source])

    from worker.chat_sync import ChatStore, ChatSnapshot
    from worker.chat_tasks import TaskLedger, identity
    from worker.chat_task_classifier import TaskDecision
    from worker.command_review import CommandReview

    store = ChatStore(tmp_path / "chats.sqlite")
    store.put(ChatSnapshot.model_validate({
        "tab_id": 42, "conversation_id": "chat-live",
        "title": "GitHub CI Integration", "generating": False,
        "messages": [
            {"role": "user", "message_id": "user-1", "complete": True,
             "text": "Bitte prüfe den Run"},
            {"role": "assistant", "message_id": "old-assistant",
             "complete": True, "text": "NAS-Status prüfen:\n\n```bash\nuptime\n```"},
            {"role": "user", "message_id": "user-2", "complete": True,
             "text": "Was ist der Status?"},
            {"role": "assistant", "message_id": "assistant-1", "complete": True,
             "text": "Der Workflow läuft: https://github.com/"
                     "Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"},
        ],
    }))
    store.put(ChatSnapshot.model_validate({
        "tab_id": 43, "conversation_id": "other-chat",
        "title": "Andere Unterhaltung", "generating": False,
        "document_nonce": "1" * 36,
        "messages": [
            {"role": "user", "message_id": "other-u", "complete": True,
             "text": "Hallo, anderer Chat"},
            {"role": "assistant", "message_id": "other-a", "complete": True,
             "text": "Hier gibt es keinen GitHub-Run"},
        ],
    }))
    ledger = TaskLedger(store)
    other = store.messages(43)[-1]
    assert ledger.begin(43, "other-chat", other)
    ledger.update(identity("other-chat", other), "DONE", TaskDecision(
        "CONTINUE_REQUIRED", "Fortsetzen", "Nächster Schritt offen", "mock-qwen", False,
    ))
    ledger.acknowledge_user_action(identity("other-chat", other))
    older, latest = store.messages(42)[1], store.messages(42)[-1]
    assert ledger.begin(42, "chat-live", older)
    ledger.update(identity("chat-live", older), "DONE", TaskDecision(
        "REVIEW_COMMAND", "NAS-Status prüfen", "Lesender Befehl", "mock-qwen", False,
        target="lab", commands=(CommandReview("uptime", "shell", "LOW", "Bekannter lesender Befehl."),)))
    ledger.acknowledge_user_action(identity("chat-live", older))
    assert ledger.begin(42, "chat-live", latest)
    ledger.update(identity("chat-live", latest), "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "GitHub Workflow überwachen", "Noch offen",
        "mock-qwen", False,
        "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"
    ))
    store.put(ChatSnapshot.model_validate({
        "tab_id": 99, "conversation_id": "archived-chat",
        "title": "Hardware-Abnahme", "generating": False, "messages": [],
    }))
    archived = {**latest, "message_id": "archived-a"}
    assert ledger.begin(99, "archived-chat", archived)
    archived_key = identity("archived-chat", archived)
    ledger.update(archived_key, "DONE", TaskDecision(
        "USER_INPUT_REQUIRED", "Typenschild benötigt", "Ein Foto fehlt", "mock-qwen", False,
        required_input="Typenschild hochladen", required_input_kind="FILE_UPLOAD",
    ))
    store.remove(99)

    command = [
        sys.executable, "-m", "worker.chat_sync_gui",
        "--extension-id", "a" * 32,
        "--bridge-config", str(tmp_path / "bridge.json"),
        "--db", str(tmp_path / "chats.sqlite"),
        "--ollama-profiles", str(tmp_path / "profiles.json"),
        "--port", "0",
    ]
    if configured_target:
        targets = tmp_path / "targets.json"
        host_key, _ = fixture_key_and_fingerprint()
        targets.write_text(json.dumps([{"host_id": "lab", "hostname": "lab.example.invalid",
                                        "port": 22, "username": "operator", "host_public_key": host_key}]),
                           encoding="utf-8")
        command.extend(["--targets", str(targets)])
    result = subprocess.run(command, env=env, capture_output=True, text=True,
                            timeout=25)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert "GUI_MESSAGE_NAVIGATION_OK" in result.stdout
