"""PySide6 desktop GUI for opted-in chats, advisory tasks and manual drafts."""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

import uvicorn

from worker.chat_sync import ChatStore, create_app
from worker.chat_outbound import OutboxError
from worker.chat_gui_pairing import (
    PairingConfigError, default_config_dir, load_pairing,
)
from worker.chat_task_classifier import ChatTaskClassifier, canonical_pull_checks
from worker.chat_tasks import ChatTaskEngine, identity
from worker.github_run_monitor import GitHubMonitorError, GitHubRunMonitor, parse_run_url
from worker.github_task_links import TaskRunLinks
from worker.operator_review_gui import load_local_targets
from worker.task_dashboard import task_view
from worker.message_presentation import message_status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--extension-id", default=None,
                        help="Only needed on first launch or when the extension changes")
    parser.add_argument("--reset-bridge-token", action="store_true",
                        help="Explicitly rotate stored development token")
    parser.add_argument("--bridge-config", type=Path,
                        default=default_config_dir() / "bridge-credentials.json")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get(
        "LOCALAPPDATA", str(Path.home()))) / "gpt-local-llm-worker" / "active-chats.sqlite3")
    parser.add_argument("--ollama-profiles", type=Path, default=Path(os.environ.get(
        "LOCALAPPDATA", str(Path.home()))) / "gpt-local-llm-worker" / "ollama-profiles.json")
    parser.add_argument("--targets", type=Path, help="Existing SSH allowlist for advisory review")
    parser.add_argument("--manual-github", action="store_true",
                        help="Require per-run confirmation for new GitHub monitoring requests")
    args = parser.parse_args()

    try:
        from PySide6.QtCore import Qt, QTimer, QUrl
        from PySide6.QtGui import QDesktopServices, QFont
        from PySide6.QtWidgets import (
            QApplication, QCheckBox, QDialog, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
            QListWidget, QMainWindow, QPushButton, QScrollArea, QSplitter,
            QStyle, QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget,
        )
    except ImportError:
        print("PySide6 fehlt: py -m pip install -e '.[gui]'", file=sys.stderr)
        return 2

    try:
        args.extension_id, token = load_pairing(
            args.bridge_config, args.extension_id,
            reset_token=args.reset_bridge_token)
    except (PairingConfigError, OSError) as exc:
        parser.error("Bridge-Konfiguration: " + str(exc))
    allowed_hosts = set()
    if args.targets is not None:
        try:
            allowed_hosts = set(load_local_targets(args.targets))
        except (ValueError, OSError) as exc:
            parser.error("SSH-Zielliste: " + str(exc))
    store = ChatStore(args.db)
    classifier = ChatTaskClassifier(args.ollama_profiles, allowed_hosts=allowed_hosts)
    github_monitor = GitHubRunMonitor(store)
    run_links = TaskRunLinks(store, github_monitor)
    tasks = ChatTaskEngine(store, classifier,
                           direct_task=None if args.manual_github else run_links.enroll_requested,
                           direct_recovery=None if args.manual_github else run_links.recover_current)
    api = create_app(store, token, args.extension_id)
    config = uvicorn.Config(api, host="127.0.0.1", port=args.port,
                            access_log=False, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("GPT Local Worker | Chat → Nachrichten → Aktionen 3.1")
            self.resize(1400, 800)
            self.chats_data = []
            self.tasks_data = []
            self.github_data = []
            self.all_chat_tasks = []
            self.messages_data = []
            self.selected_task = None
            self.selected_message_key = None
            self.selected_chat_identity = None
            self.message_selection = {}
            self.setObjectName("chatTasksWindow")

            root = QWidget()
            self.setCentralWidget(root)
            layout = QVBoxLayout(root)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(8)

            banner = QLabel("CHATS   →   NACHRICHTEN   →   ANALYSE & AKTIONEN   |   Version 3.1")
            banner.setStyleSheet("font-size: 18px; font-weight: 600; padding: 6px 0;")
            layout.addWidget(banner, 0)
            header = QHBoxLayout()
            self.status = QLabel(
                f"Bridge 127.0.0.1:{args.port} | Verbindungen lokal")
            header.addWidget(self.status, 1)
            self.pending_actions_button = QPushButton("Deine Aktion nötig (0)")
            self.pending_actions_button.clicked.connect(self.show_pending_user_actions)
            header.addWidget(self.pending_actions_button)
            copy_button = QPushButton("Bridge-Token kopieren")
            copy_button.clicked.connect(
                lambda: QApplication.clipboard().setText(token))
            header.addWidget(copy_button, 0)
            layout.addLayout(header)

            splitter = QSplitter(Qt.Horizontal)
            splitter.setChildrenCollapsible(False)

            # Column 1: an opted-in, online Brave chat.
            chat_column = QWidget()
            chat_layout = QVBoxLayout(chat_column)
            chat_layout.setContentsMargins(0, 0, 0, 0)
            chat_layout.addWidget(QLabel("1   CHATS"))
            self.chats = QListWidget()
            self.chats.setObjectName("activeChatList")
            self.chats.currentRowChanged.connect(self.on_chat_selected)
            chat_layout.addWidget(self.chats, 1)
            splitter.addWidget(chat_column)

            # Column 2: every synchronized user and assistant message,
            # including unclassified older messages and the full chosen text.
            message_column = QWidget()
            message_layout = QVBoxLayout(message_column)
            message_layout.setContentsMargins(0, 0, 0, 0)
            message_layout.addWidget(QLabel("2   NACHRICHTEN IM AUSGEWÄHLTEN CHAT"))
            self.message_list = QListWidget()
            self.message_list.setObjectName("chatMessageList")
            self.message_list.currentRowChanged.connect(self.on_message_selected)
            message_layout.addWidget(self.message_list, 2)
            message_layout.addWidget(QLabel("INHALT DER AUSGEWÄHLTEN NACHRICHT"))
            self.messages = QTextEdit()
            self.messages.setObjectName("selectedMessageText")
            self.messages.setReadOnly(True)
            self.messages.setFont(QFont("Consolas", 10))
            message_layout.addWidget(self.messages, 3)
            splitter.addWidget(message_column)

            # Column 3: only the task bound to the selected message. No
            # competing global task list, historical task pile or raw chat.
            right_scroll = QScrollArea()
            right_scroll.setWidgetResizable(True)
            right_scroll.setFrameShape(QScrollArea.NoFrame)
            detail_column = QWidget()
            detail_layout = QVBoxLayout(detail_column)
            detail_layout.setContentsMargins(8, 0, 4, 8)
            detail_layout.setSpacing(10)
            detail_layout.addWidget(QLabel("3   ANALYSE & MÖGLICHE AKTIONEN"))
            self.message_reference = QLabel("Wähle links eine Nachricht aus.")
            self.message_reference.setObjectName("selectedMessageReference")
            self.message_reference.setWordWrap(True)
            detail_layout.addWidget(self.message_reference)

            self.overview = QLabel("Keine Nachricht ausgewählt.")
            self.overview.setObjectName("taskOverview")
            self.overview.setWordWrap(True)
            self.overview.setStyleSheet(
                "QLabel#taskOverview { padding: 12px; border: 1px solid "
                "palette(mid); border-radius: 6px; background: "
                "palette(alternate-base); font-size: 14px; font-weight: 600; }")
            detail_layout.addWidget(self.overview)
            self.analysis_explanation = QLabel("")
            self.analysis_explanation.setObjectName("analysisExplanation")
            self.analysis_explanation.setWordWrap(True)
            self.analysis_explanation.setTextInteractionFlags(Qt.TextSelectableByMouse)
            detail_layout.addWidget(self.analysis_explanation)
            self.analysis_source = QLabel("")
            self.analysis_source.setObjectName("analysisSource")
            self.analysis_source.setWordWrap(True)
            self.analysis_source.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.analysis_source.setStyleSheet("font-size: 11px;")
            detail_layout.addWidget(self.analysis_source)

            detail_layout.addWidget(QLabel("MÖGLICHE NÄCHSTE AKTION"))
            self.next_action = QLabel("Nachricht auswählen.")
            self.next_action.setWordWrap(True)
            self.next_action.setObjectName("nextAction")
            detail_layout.addWidget(self.next_action)

            self.review_details = QTextEdit()
            self.review_details.setObjectName("commandReview")
            self.review_details.setReadOnly(True)
            self.review_details.setFont(QFont("Consolas", 10))
            self.review_details.setMinimumHeight(180)
            detail_layout.addWidget(self.review_details)
            self.analyze_button = QPushButton("Ausgewählte ChatGPT-Antwort analysieren")
            self.analyze_button.setObjectName("analyzeSelectedMessage")
            self.analyze_button.clicked.connect(self.analyze_selected)
            self.analyze_button.setEnabled(False)
            detail_layout.addWidget(self.analyze_button)

            self.github_heading = QLabel("GITHUB-ACTIONS-RUN DIESER NACHRICHT")
            detail_layout.addWidget(self.github_heading)
            self.proposed_run = QLabel("Kein GitHub-Run zugeordnet.")
            self.proposed_run.setObjectName("workflowSummary")
            self.proposed_run.setWordWrap(True)
            self.proposed_run.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.proposed_run.setStyleSheet(
                "QLabel#workflowSummary { padding: 10px; border: 1px solid "
                "palette(mid); border-radius: 6px; background: palette(alternate-base); }")
            detail_layout.addWidget(self.proposed_run)
            self.approve_run = QPushButton("Diesen GitHub-Run überwachen")
            self.approve_run.clicked.connect(self.approve_selected_run)
            self.approve_run.setVisible(False)
            detail_layout.addWidget(self.approve_run)
            self.open_run_button = QPushButton("Run auf GitHub öffnen")
            self.open_run_button.clicked.connect(self.open_selected_run)
            self.open_run_button.setVisible(False)
            detail_layout.addWidget(self.open_run_button)

            self.outbound_status = QLabel("")
            self.outbound_status.setWordWrap(True)
            detail_layout.addWidget(self.outbound_status)
            self.auto_reply = QCheckBox("Autoantwort für diesen Chat")
            self.auto_reply.setToolTip("Sendet passende Antworten auf neu erfasste Nachrichten in diesem Chat.")
            self.auto_reply.toggled.connect(self.set_auto_reply)
            detail_layout.addWidget(self.auto_reply)
            self.send_reply = QPushButton("Vorschlag senden")
            self.send_reply.clicked.connect(self.send_suggested_reply)
            detail_layout.addWidget(self.send_reply)
            self.selected_reply = None
            self.new_draft = QPushButton("Nachricht an diesen Chat entwerfen")
            self.new_draft.clicked.connect(self.create_draft)
            detail_layout.addWidget(self.new_draft)
            self.cancel_draft = QPushButton("Entwurf verwerfen")
            self.cancel_draft.clicked.connect(self.discard_draft)
            detail_layout.addWidget(self.cancel_draft)

            # A checkable QGroupBox disables children but does not hide them.
            # Put each section in a dedicated container and actually collapse it.
            self.technical_group = QGroupBox("Technische Diagnose")
            self.technical_group.setCheckable(True)
            self.technical_group.setChecked(False)
            technical_layout = QVBoxLayout(self.technical_group)
            self.technical_content = QWidget()
            technical_content_layout = QVBoxLayout(self.technical_content)
            technical_content_layout.setContentsMargins(0, 0, 0, 0)
            self.task_details = QTextEdit()
            self.task_details.setReadOnly(True)
            self.task_details.setFont(QFont("Consolas", 9))
            self.task_details.setMinimumHeight(100)
            self.task_details.setMaximumHeight(190)
            technical_content_layout.addWidget(self.task_details)
            technical_layout.addWidget(self.technical_content)
            detail_layout.addWidget(self.technical_group)

            self.advanced_github = QGroupBox("Zusätzliche GitHub-Runs verwalten")
            self.advanced_github.setCheckable(True)
            self.advanced_github.setChecked(False)
            github_layout = QVBoxLayout(self.advanced_github)
            self.github_content = QWidget()
            github_content_layout = QVBoxLayout(self.github_content)
            github_content_layout.setContentsMargins(0, 0, 0, 0)
            github_content_layout.addWidget(QLabel("Run-URL manuell hinzufügen"))
            self.github_url = QLineEdit()
            self.github_url.setPlaceholderText(
                "https://github.com/OWNER/REPO/actions/runs/123456789")
            self.github_url.textChanged.connect(self.on_github_url_changed)
            github_content_layout.addWidget(self.github_url)
            github_buttons = QHBoxLayout()
            self.github_watch_button = QPushButton("Run überwachen")
            self.github_watch_button.setEnabled(False)
            self.github_watch_button.clicked.connect(self.watch_run)
            github_buttons.addWidget(self.github_watch_button)
            self.github_unwatch_button = QPushButton("Überwachung beenden")
            self.github_unwatch_button.clicked.connect(self.unwatch_run)
            github_buttons.addWidget(self.github_unwatch_button)
            manual_open = QPushButton("Öffnen")
            manual_open.clicked.connect(self.open_listed_run)
            github_buttons.addWidget(manual_open)
            github_content_layout.addLayout(github_buttons)
            self.github_runs = QListWidget()
            self.github_runs.setMinimumHeight(100)
            self.github_runs.setMaximumHeight(180)
            github_content_layout.addWidget(self.github_runs)
            self.github_message = QLabel("")
            self.github_message.setObjectName("manualGithubMessage")
            self.github_message.setWordWrap(True)
            self.github_message.setVisible(False)
            github_content_layout.addWidget(self.github_message)
            github_layout.addWidget(self.github_content)
            detail_layout.addWidget(self.advanced_github)
            detail_layout.addStretch(1)
            right_scroll.setWidget(detail_column)
            splitter.addWidget(right_scroll)
            splitter.setSizes([275, 540, 575])
            layout.addWidget(splitter, 1)

            self.technical_group.toggled.connect(
                self.technical_content.setVisible)
            self.advanced_github.toggled.connect(
                self.github_content.setVisible)
            self.technical_content.hide()
            self.github_content.hide()
            for label in (self.message_reference, self.analysis_explanation, self.next_action,
                          self.proposed_run, self.outbound_status):
                label.setTextFormat(Qt.PlainText)

            self.model_status = QLabel("Systemstatus: Ollama noch nicht geprüft")
            layout.addWidget(self.model_status, 0)
            self.notified_run_url = None
            self.open_notified_run = QPushButton("Gemeldeten Run öffnen")
            self.open_notified_run.clicked.connect(lambda: QDesktopServices.openUrl(
                QUrl(self.notified_run_url)) if self.notified_run_url else None)
            self.statusBar().addPermanentWidget(self.open_notified_run)
            self.open_notified_run.hide()
            self.tray = None
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = QSystemTrayIcon(
                    self.style().standardIcon(QStyle.SP_ComputerIcon), self)
                self.tray.setToolTip("GPT Local Worker | Aufgabenbenachrichtigungen")
                self.tray.show()

            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(1500)
            # Avoid doing heavy database/UI work before window.show().
            QTimer.singleShot(0, self.refresh)

        def toggle_section(self, section, checked):
            for child in section.findChildren(
                    QWidget, options=Qt.FindDirectChildrenOnly):
                child.setVisible(checked)

        def on_chat_selected(self, _index):
            self.github_message.clear()
            self.github_message.hide()
            self.refresh()

        def on_message_selected(self, _index):
            item = self.message_list.currentItem()
            if item:
                self.selected_message_key = item.data(Qt.UserRole)
                if self.selected_chat_identity:
                    self.message_selection[self.selected_chat_identity] = self.selected_message_key
            self.render_selected()

        def refresh(self):
            tasks.tick()
            self.chats_data = sorted(store.list(), key=lambda chat: chat["tab_id"])
            desired = [chat["tab_id"] for chat in self.chats_data]
            present = [self.chats.item(i).data(Qt.UserRole)
                       for i in range(self.chats.count())]
            chosen_item = self.chats.currentItem()
            chosen = chosen_item.data(Qt.UserRole) if chosen_item else None
            if desired != present:
                self.chats.blockSignals(True)
                self.chats.clear()
                for chat in self.chats_data:
                    item = self.chats.addItem("")
                    self.chats.item(self.chats.count() - 1).setData(
                        Qt.UserRole, chat["tab_id"])
                self.chats.setCurrentRow(
                    desired.index(chosen) if chosen in desired
                    else 0 if desired else -1)
                self.chats.blockSignals(False)
            elif self.chats.currentRow() < 0 and desired:
                self.chats.blockSignals(True)
                self.chats.setCurrentRow(0)
                self.chats.blockSignals(False)
            for i, chat in enumerate(self.chats_data):
                label = (("● LIVE  " if chat["online"] else "○ OFFLINE  ") +
                         chat["title"][:90])
                if self.chats.item(i).text() != label:
                    self.chats.item(i).setText(label)
            selected = self.chats.currentItem()
            tab = selected.data(Qt.UserRole) if selected else None
            chat = next((row for row in self.chats_data
                         if row["tab_id"] == tab), None)
            identity_key = ((chat["tab_id"], chat["conversation_id"])
                            if chat else None)
            changed_chat = identity_key != self.selected_chat_identity
            if changed_chat:
                self.selected_chat_identity = identity_key
                self.selected_message_key = self.message_selection.get(identity_key)

            self.messages_data = store.messages(tab, conversation_id=chat["conversation_id"]) if chat else []
            self.all_chat_tasks = tasks.ledger.list({chat["conversation_id"]} if chat else set())
            if chat and chat["online"] and not chat["generating"]:
                waits = {task["task_id"]: task for task in self.all_chat_tasks
                         if task["status"] == "DONE" and task["action"] == "WAIT_GITHUB_ACTIONS"}
                for index, message in enumerate(self.messages_data):
                    task = waits.get(identity(chat["conversation_id"], message))
                    if task:
                        run_links.propose(task, chat, self.messages_data[:index + 1])
            self.refresh_message_list(changed_chat)
            self.render_selected()
            self.render_github_runs()
            self.notify_user_tasks()

            try:
                profile, _ = classifier.profiles.load()
                line = (f'Ollama: {profile["name"]} | {profile["model"]} | '
                        f'{profile["url"]} | Warteschlange: {tasks.jobs.qsize()}')
            except Exception as exc:
                line = "Ollama-Konfiguration: " + type(exc).__name__
            if self.model_status.text() != line:
                self.model_status.setText(line)

        def refresh_message_list(self, changed_chat=False):
            keys = [(m["message_id"], m["sha256"]) for m in self.messages_data]
            old_keys = [self.message_list.item(i).data(Qt.UserRole)
                        for i in range(self.message_list.count())]
            previous = self.selected_message_key
            if keys != old_keys or changed_chat:
                self.message_list.blockSignals(True)
                self.message_list.clear()
                for m in self.messages_data:
                    self.message_list.addItem("")
                    self.message_list.item(self.message_list.count() - 1).setData(
                        Qt.UserRole, (m["message_id"], m["sha256"]))
                if previous in keys:
                    target = keys.index(previous)
                else:
                    target = len(keys) - 1
                self.message_list.setCurrentRow(target)
                self.message_list.blockSignals(False)
            elif self.message_list.currentRow() < 0 and keys:
                self.message_list.blockSignals(True)
                self.message_list.setCurrentRow(len(keys) - 1)
                self.message_list.blockSignals(False)
            chat = next((c for c in self.chats_data
                         if self.selected_chat_identity and
                         (c["tab_id"], c["conversation_id"]) ==
                         self.selected_chat_identity), None)
            by_id = {task["task_id"]: task for task in self.all_chat_tasks}
            for i, m in enumerate(self.messages_data):
                preview = " ".join(m["text"].split())[:115] or "(leere Nachricht)"
                role = "CHATGPT" if m["role"] == "assistant" else "DU"
                linked_task = None
                if chat and m["role"] == "assistant":
                    task_id = identity(chat["conversation_id"], m)
                    linked_task = by_id.get(task_id)
                link = run_links.status(linked_task["task_id"]) if linked_task else None
                state = message_status(m, linked_task, link, generating=bool(chat and chat["generating"]))
                label = f'#{m["ordinal"] + 1}  {role}  |  {state}\n{preview}'
                item = self.message_list.item(i)
                if item.text() != label:
                    item.setText(label)
            selected = self.message_list.currentItem()
            self.selected_message_key = selected.data(Qt.UserRole) if selected else None

        def selected_context(self):
            item = self.chats.currentItem()
            tab = item.data(Qt.UserRole) if item else None
            chat = next((c for c in self.chats_data if c["tab_id"] == tab), None)
            selected = self.message_list.currentRow()
            message = (self.messages_data[selected]
                       if 0 <= selected < len(self.messages_data) else None)
            task = None
            if chat and message and message["role"] == "assistant":
                task_id = identity(chat["conversation_id"], message)
                task = next((t for t in self.all_chat_tasks
                             if t["task_id"] == task_id), None)
            return chat, message, task

        def render_selected(self):
            chat, message, task = self.selected_context()
            self.selected_task = task
            if message is None:
                self.message_reference.setText("Keine Nachricht ausgewählt.")
                if self.messages.toPlainText():
                    self.messages.clear()
            else:
                role = "ChatGPT" if message["role"] == "assistant" else "Du"
                self.message_reference.setText(
                    f'Chat: {chat["title"]}  |  Nachricht #{message["ordinal"] + 1}'
                    f'  |  Absender: {role}')
                if self.messages.toPlainText() != message["text"]:
                    self.messages.setPlainText(message["text"])
            analyze_ok = bool(chat and message and chat["online"] and not chat["generating"]
                              and message["role"] == "assistant" and message["complete"])
            direct_request = bool(task and task.get("run_resolution") in {"direct_request", "direct_follow_up"})
            self.analyze_button.setVisible(analyze_ok and not direct_request)
            self.analyze_button.setEnabled(analyze_ok and
                                           not (task and task["status"] in ("QUEUED", "ANALYZING")))

            link = run_links.status(task["task_id"]) if task else None
            if task and task.get("run_resolution") == "pull_request":
                link = None
            if link and not link["approved"] and (task["status"] != "DONE" or
                    task["action"] != "WAIT_GITHUB_ACTIONS" or
                    (task.get("run_resolution") and task.get("github_run_url") != link["url"])):
                link = None
            if message is None:
                headline, explanation, step = (
                    "Keine Nachricht", "Wähle einen Chat und dann eine Nachricht.",
                    "Keine Aktion erforderlich.")
            elif message["role"] == "user":
                headline, explanation, step = (
                    "Benutzernachricht", "Benutzernachrichten werden nicht als Arbeitsauftrag klassifiziert.",
                    "Wähle eine ChatGPT-Antwort, um deren Analyse zu sehen.")
            elif not message["complete"]:
                headline = "ChatGPT schreibt noch" if chat["generating"] else "Antwortabschluss noch nicht bestätigt"
                explanation = "Die Analyse beginnt, sobald Brave den Abschluss bestätigt."
                step = "Wenn ChatGPT bereits fertig ist, im Brave-Popup „Jetzt synchronisieren“ wählen."
            elif not task:
                headline, explanation, step = (
                    "Noch keine Analyse für diese Antwort",
                    "Für diese Antwort wurde noch kein automatischer Analyseauftrag empfangen.",
                    "Die ausgewählte Antwort kann manuell analysiert werden.")
            else:
                state = task_view(task, link)
                headline = state["headline"]
                explanation = "\n".join(part for part in (
                    task.get("summary"), task["reason"]) if part) or "Keine Begründung gespeichert."
                step = state["next_step"]
            self.overview.setText(headline)
            # Color encodes a verified outcome, not the Ollama DONE status.
            if (link and link["approved"] and link["run"]
                    and link["run"]["status"] == "completed"):
                color = ("#208050" if link["run"].get("conclusion") == "success"
                         else "#ae4242")
                self.overview.setStyleSheet(
                    "QLabel#taskOverview { padding: 12px; border: 2px solid " +
                    color + "; border-radius: 6px; background: "
                    "palette(alternate-base); font-size: 14px; font-weight: 600; }")
            else:
                self.overview.setStyleSheet(
                    "QLabel#taskOverview { padding: 12px; border: 1px solid "
                    "palette(mid); border-radius: 6px; background: "
                    "palette(alternate-base); font-size: 14px; font-weight: 600; }")
            self.analysis_explanation.setText(explanation)
            if direct_request:
                self.analysis_source.setText("Direkter Nutzerauftrag · GitHub-Überwachung automatisch aufgenommen")
            elif task:
                if task.get("run_resolution") == "pull_request":
                    self.analysis_source.setText("CI-Wartehinweis im Antworttext")
                else:
                    self.analysis_source.setText(
                        "Ollama: " + (task["model"] or "nicht angegeben") +
                        "  |  " + ("Analyse abgeschlossen" if task["status"] == "DONE"
                                   else "Analyse: " + task["status"]))
            else:
                self.analysis_source.setText("")
            self.next_action.setText(step)
            is_review = bool(task and task["action"] == "REVIEW_COMMAND" and task["status"] == "DONE")
            if is_review:
                target = task.get("target")
                text = ["Zielsystem — " + (target if target in allowed_hosts else "ungeklärt")]
                text.extend(
                    f'{command["shell"]} · {command["risk"]} · {command["risk_reason"]}\n{command["text"]}'
                    for command in task.get("commands", ())
                )
                if not task.get("commands"):
                    text.append("Erneut analysieren, um die Originalbefehle zu übernehmen.")
                contents = "\n\n".join(text)
                if self.review_details.toPlainText() != contents:
                    self.review_details.setPlainText(contents)
            self.review_details.setVisible(is_review)

            if task:
                state = task_view(task, link)
                self.proposed_run.setText(state["workflow"])
                self.approve_run.setText(state["button"])
                self.approve_run.setVisible(state["can_approve"] and analyze_ok)
                self.open_run_button.setText("PR-Checks öffnen" if task.get("run_resolution") == "pull_request"
                                             else "Run auf GitHub öffnen")
                self.open_run_button.setVisible(bool(state["url"]))
                details = (
                    f'Task-ID: {task["task_id"]}\n'
                    f'Klassifikationsstatus: {task["status"]}\n'
                    f'Modell: {task["model"] or "-"}\n'
                    f'GitHub-Run: {task.get("github_run_url") or "-"}\n'
                    'Hinweis: Klassifikation ist keine Ausführung.')
            else:
                self.proposed_run.setText("Für diese Nachricht kein GitHub-Run zugeordnet.")
                self.approve_run.setVisible(False)
                self.open_run_button.setVisible(False)
                details = "Keine Klassifikation für diese Nachricht gespeichert."
            if self.task_details.toPlainText() != details:
                self.task_details.setPlainText(details)
            show_run = bool(link or (task and task["action"] == "WAIT_GITHUB_ACTIONS"))
            self.github_heading.setVisible(show_run)
            self.proposed_run.setVisible(show_run)
            self.analysis_source.setVisible(bool(task))
            self.render_draft(chat, message, task)
            # Avoid old runs appearing as if they belong to an unrelated
            # selected answer. Global run history stays in manual management.

        def render_github_runs(self):
            self.github_data = github_monitor.list()
            wanted = [run["url"] for run in self.github_data]
            old_urls = [
                self.github_runs.item(i).data(Qt.UserRole)
                for i in range(self.github_runs.count())
            ]
            old_selected = self.github_runs.currentItem()
            selected_url = (old_selected.data(Qt.UserRole)
                            if old_selected else None)
            if wanted != old_urls:
                self.github_runs.blockSignals(True)
                self.github_runs.clear()
                for run in self.github_data:
                    self.github_runs.addItem("")
                    self.github_runs.item(self.github_runs.count()-1).setData(
                        Qt.UserRole, run["url"])
                target = (wanted.index(selected_url)
                          if selected_url in wanted else
                          0 if wanted else -1)
                self.github_runs.setCurrentRow(target)
                self.github_runs.blockSignals(False)
            for i, run in enumerate(self.github_data):
                result = (run["conclusion"] or run["status"]).upper()
                state = "Aktiv" if run["active"] else "Beendet"
                origins = run_links.origins(run["url"])
                message = "\n".join([f'{result} | {state} | {run["name"] or "GitHub Actions"}',
                                     run["url"], *origins])
                if run["error"] == "github_run_unavailable":
                    message += "\nRun nicht abrufbar. Bei einem privaten Repository GitHub-Anmeldung prüfen."
                elif run["error"] == "github_rerun_not_found":
                    message += "\nGitHub hat keinen neuen Versuch für diesen Run gemeldet."
                item = self.github_runs.item(i)
                if item.text() != message:
                    item.setText(message)
            for run in reversed(self.github_data):
                if run["status"] not in ("completed", "ERROR") or run["active"]:
                    continue
                delivered = run["notified"] if run["status"] == "completed" else run["error_notified"]
                if delivered or not github_monitor.take_notification(run["url"], run["status"]):
                    continue
                result = {"success": "erfolgreich", "failure": "fehlgeschlagen",
                          "cancelled": "abgebrochen", "ERROR": "Überwachung fehlgeschlagen"
                          }.get(run["conclusion"] or run["status"], run["conclusion"] or "abgeschlossen")
                address = parse_run_url(run["url"])
                origin = "\n".join(run_links.origins(run["url"])) or "Manuell hinzugefügt"
                description = f'{address.owner}/{address.repo} · {run["name"] or "Workflow"} · Run {address.run_id}'
                if run["error"] == "github_run_unavailable":
                    description += "\nRun nicht abrufbar. Bei einem privaten Repository GitHub-Anmeldung prüfen."
                elif run["error"] == "github_rerun_not_found":
                    description += "\nGitHub hat keinen neuen Versuch für diesen Run gemeldet."
                self.notified_run_url = address.url
                self.open_notified_run.show()
                self.statusBar().showMessage(f"GitHub Actions · {result} · {description} · {origin}", 20000)
                if self.tray is not None:
                    self.tray.showMessage("GitHub Actions · " + result, description + "\n" + origin,
                                          QSystemTrayIcon.Information, 8000)

        def open_selected_run(self):
            if not self.selected_task:
                return
            link = run_links.get(self.selected_task["task_id"])
            if self.selected_task.get("run_resolution") == "pull_request":
                if checks := canonical_pull_checks(self.selected_task.get("github_pull_checks_url")):
                    QDesktopServices.openUrl(QUrl(checks))
                return
            if not link:
                return
            try:
                canonical = parse_run_url(link["url"]).url
            except GitHubMonitorError:
                return
            QDesktopServices.openUrl(QUrl(canonical))

        def approve_selected_run(self):
            chat, message, task = self.selected_context()
            if not (chat and message and task
                    and message["role"] == "assistant" and message["complete"]
                    and chat["online"] and not chat["generating"]):
                self.set_github_feedback("Freigabe abgelehnt. Die ausgewählte Antwort muss abgeschlossen sein.")
                return
            link = run_links.get(task["task_id"])
            if not link or link["approved"]:
                return
            try:
                run_links.approve(task["task_id"], expected_url=link["url"], tab_id=chat["tab_id"])
            except GitHubMonitorError as exc:
                self.set_github_feedback("Freigabe abgelehnt: " + str(exc))
                return
            self.set_github_feedback("Überwachung für ausgewählte Nachricht freigegeben.")
            self.refresh()

        def on_github_url_changed(self, value):
            self.github_watch_button.setEnabled(bool(value.strip()))
            self.github_message.clear()
            self.github_message.hide()

        def set_github_feedback(self, value):
            self.github_message.setText(value)
            self.github_message.setVisible(bool(value))

        def watch_run(self):
            raw = self.github_url.text().strip()
            if not raw:
                return
            try:
                url = github_monitor.watch(raw)
            except GitHubMonitorError as exc:
                self.set_github_feedback("Ungültiger GitHub-Run-Link: " + str(exc))
                return
            self.github_url.clear()
            self.set_github_feedback("Run wird lesend überwacht: " + url)
            self.render_github_runs()

        def unwatch_run(self):
            item = self.github_runs.currentItem()
            if item is None:
                self.set_github_feedback("Bitte einen Run auswählen.")
                return
            github_monitor.unwatch(item.data(Qt.UserRole))
            self.set_github_feedback("Überwachung beendet.")
            self.render_github_runs()

        def open_listed_run(self):
            item = self.github_runs.currentItem()
            if item:
                QDesktopServices.openUrl(QUrl(parse_run_url(item.data(Qt.UserRole)).url))

        def render_draft(self, chat, message, task):
            self.auto_reply.setVisible(bool(chat))
            self.auto_reply.blockSignals(True)
            self.auto_reply.setChecked(bool(chat and store.outbox.auto_enabled(chat["conversation_id"])))
            self.auto_reply.blockSignals(False)
            self.selected_reply = None
            if chat and chat["online"] and message and task and task["status"] == "DONE" and task["action"] in {
                "CONTINUE_REQUIRED", "WAIT_GITHUB_ACTIONS",
            }:
                address = (chat["tab_id"], chat["conversation_id"], message["message_id"], message["sha256"])
                text = store.outbox.suggested_reply(*address)
                if text:
                    self.selected_reply = (*address, text)
                    self.send_reply.setText(f'„{text}“ senden')
            self.send_reply.setVisible(self.selected_reply is not None)
            self.current_draft = (store.outbox.latest(chat["tab_id"], chat["conversation_id"],
                                                     message["message_id"], message["sha256"])
                                  if chat and message else None)
            draft = self.current_draft
            state = draft["status"] if draft else ""
            self.new_draft.setVisible(bool(chat and message and message["complete"]))
            self.new_draft.setEnabled(bool(chat and chat["online"] and state not in {
                "AWAITING_APPROVAL", "READY", "SENDING"}))
            self.cancel_draft.setVisible(state in {"AWAITING_APPROVAL", "READY"})
            description = {
                "AWAITING_APPROVAL": "Entwurf wartet auf Prüfung und Bestätigung im Brave-Popup.",
                "READY": "Antwort wartet auf den nächsten Abgleich mit Brave.",
                "SENDING": "Brave prüft den Versand im Ursprungs-Chat.",
                "SENT": "Neuer Chatbeitrag im Ursprungs-Chat bestätigt.",
                "FAILED": "Versand fehlgeschlagen.",
                "CANCELLED": "Entwurf verworfen.",
            }.get(state, "")
            if state == "FAILED":
                description += " " + {
                    "tab_closed_or_changed": "Der Tab wurde geschlossen oder der Chat gewechselt.",
                    "document_changed": "Der Tab oder die Ursprungsnachricht wurde geändert.",
                    "origin_message_changed": "Die ursprüngliche Nachricht wurde geändert.",
                    "generation_active": "ChatGPT schreibt gerade.",
                    "composer_not_empty": "Im Ziel-Chat steht bereits ein Entwurf.",
                    "composer_unavailable": "Eingabefeld nicht verfügbar.",
                    "send_unavailable": "Senden-Schaltfläche nicht verfügbar. Der Vorschlag kann erneut gesendet werden.",
                    "confirmation_missing": "Kein passender Beitrag sichtbar. Ziel-Chat vor einem neuen Versuch prüfen.",
                    "delivery_uncertain": "Status unklar. Ziel-Chat vor einem neuen Versuch prüfen.",
                }.get(draft["error"], "")
            self.outbound_status.setText(description)

        def set_auto_reply(self, enabled):
            chat, _, _ = self.selected_context()
            if chat:
                store.outbox.set_auto(chat["conversation_id"], enabled)
                self.refresh()

        def send_suggested_reply(self):
            if self.selected_reply is None:
                return
            try:
                store.outbox.send_suggestion(*self.selected_reply)
            except OutboxError:
                self.refresh()
                self.outbound_status.setText("Der Vorschlag ist nicht mehr aktuell.")
                return
            self.refresh()

        def create_draft(self):
            chat, message, _ = self.selected_context()
            if not chat or not message or not message["complete"]:
                return
            text, confirmed = QInputDialog.getMultiLineText(
                self, "Entwurf für ChatGPT",
                f'Tab {chat["tab_id"]} | Chat {chat["conversation_id"]}\n'
                'Text eingeben und anschließend in Brave prüfen.')
            if not confirmed:
                return
            try:
                if token in text:
                    raise OutboxError("possible_secret")
                store.outbox.create(chat["tab_id"], chat["conversation_id"],
                                    message["message_id"], message["sha256"], text)
            except OutboxError as exc:
                self.outbound_status.setText({
                    "possible_secret": "Der Text enthält mögliche Zugangsdaten.",
                    "origin_unavailable": "Ursprungs-Chat oder Nachricht nicht verfügbar. Brave neu synchronisieren.",
                    "existing_draft": "Für diesen Chat wartet bereits ein anderer Entwurf.",
                }.get(str(exc), "Entwurf ist leer, zu lang oder enthält ungültige Zeichen."))
                return
            self.refresh()

        def discard_draft(self):
            if self.current_draft:
                store.outbox.cancel(self.current_draft["job_id"])
                self.refresh()

        def analyze_selected(self):
            chat, message, task = self.selected_context()
            if not (chat and message
                    and message["role"] == "assistant" and message["complete"]
                    and chat["online"] and not chat["generating"]):
                return
            if not tasks.enqueue(chat["tab_id"], manual=True, conversation_id=chat["conversation_id"],
                                 message_key=(message["message_id"], message["sha256"])):
                self.model_status.setText("Analyse läuft bereits oder Antwort ist nicht abgeschlossen.")
            self.refresh()

        @staticmethod
        def user_action_message(row):
            return {
                "CONTINUE_REQUIRED": row.get("suggested_next_step") or "ChatGPT wartet auf die Fortsetzung.",
                "USER_INPUT_REQUIRED": row.get("required_input") or row["reason"] or row["title"],
                "REVIEW_COMMAND": "Erkannten Befehl in der GUI prüfen.",
            }[row["action"]]

        @staticmethod
        def user_action_kind(row):
            if row["action"] == "REVIEW_COMMAND":
                return "Befehl prüfen"
            if row["action"] == "CONTINUE_REQUIRED":
                return "Fortsetzung anstoßen"
            return {
                "FILE_UPLOAD": "Datei oder Foto hochladen",
                "APPROVAL": "Freigabe erforderlich",
                "DECISION": "Entscheidung erforderlich",
                "INFORMATION": "Information benötigt",
                "MANUAL_STEP": "Manueller Schritt erforderlich",
            }.get(row.get("required_input_kind"), "Eingabe erforderlich")

        @staticmethod
        def user_action_chat(row):
            title = " ".join(row["chat_title"].replace("\0", "").split())
            if title:
                return title
            return "ID " + row["conversation_id"]

        def show_pending_user_actions(self):
            dialog = QDialog(self)
            dialog.setWindowTitle("Deine Aktion nötig")
            dialog.resize(700, 470)
            layout = QVBoxLayout(dialog)
            entries = QListWidget()
            layout.addWidget(entries, 1)
            details = QTextEdit()
            details.setReadOnly(True)
            layout.addWidget(details, 2)
            buttons = QHBoxLayout()
            layout.addLayout(buttons)
            acknowledge = QPushButton("Als gelesen markieren")
            buttons.addWidget(acknowledge)
            close = QPushButton("Schließen")
            buttons.addWidget(close)
            close.clicked.connect(dialog.accept)

            def display():
                item = entries.currentItem()
                acknowledge.setEnabled(item is not None)
                if item is None:
                    details.setPlainText("Keine ungelesenen Aktionen.")
                    return
                row = item.data(Qt.UserRole)
                lines = [self.user_action_kind(row), self.user_action_message(row), row["reason"]]
                for command in row.get("commands", ()):
                    lines.append(f'{command["shell"]} · {command["risk"]}\n{command["text"]}')
                details.setPlainText("\n\n".join(dict.fromkeys(filter(None, lines))))

            def populate():
                entries.clear()
                for row in tasks.ledger.pending_user_actions():
                    entries.addItem(f'{row["title"]} · {self.user_action_chat(row)}')
                    entries.item(entries.count() - 1).setData(Qt.UserRole, row)
                entries.setCurrentRow(0)
                display()

            def mark_read():
                item = entries.currentItem()
                if item is not None:
                    tasks.ledger.acknowledge_user_action(item.data(Qt.UserRole)["task_id"])
                    populate()
                    self.notify_user_tasks()

            entries.currentRowChanged.connect(display)
            acknowledge.clicked.connect(mark_read)
            populate()
            dialog.exec()

        def notify_user_tasks(self):
            pending = tasks.ledger.pending_user_actions()
            self.pending_actions_button.setText(f"Deine Aktion nötig ({len(pending)})")
            self.pending_actions_button.setEnabled(bool(pending))
            for row in pending:
                if row["notified"]:
                    continue
                chat = self.user_action_chat(row)
                title = "Chat · " + (chat if len(chat) <= 55 else chat[:54] + "…")
                kind = self.user_action_kind(row)
                detail = " ".join(self.user_action_message(row).replace("\0", "").split())
                if self.tray is not None:
                    message = kind + "\n" + (detail if len(detail) <= 200 else detail[:199] + "…")
                    self.tray.showMessage(title, message, QSystemTrayIcon.Information, 8000)
                else:
                    self.statusBar().showMessage(f"{title} | {kind} · {detail}", 15000)
                tasks.ledger.mark_notified(row["task_id"])

        def closeEvent(self, event):
            self.timer.stop()
            tasks.shutdown()
            github_monitor.shutdown()
            server.should_exit = True
            if self.tray:
                self.tray.hide()
            super().closeEvent(event)

    app = QApplication(sys.argv[:1])
    window = Window()
    window.show()

    # Qt's native event loop may starve Python's SIGINT handler on Windows.
    # This lightweight timer gives Python an opportunity to process Ctrl+C.
    try:
        signal.signal(signal.SIGINT, lambda *_: app.quit())
    except (ValueError, OSError):
        pass
    signal_pump = QTimer()
    signal_pump.timeout.connect(lambda: None)
    signal_pump.start(200)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
