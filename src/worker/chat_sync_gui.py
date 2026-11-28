"""PySide6 desktop GUI for opted-in chats and advisory Ollama tasks.

No action modules, GitHub polling, SSH execution, or automatic browser send.
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

import uvicorn

from worker.chat_sync import ChatStore, create_app
from worker.chat_gui_pairing import (
    PairingConfigError, default_config_dir, load_pairing,
)
from worker.chat_task_classifier import ChatTaskClassifier
from worker.chat_tasks import ChatTaskEngine, ACTIONS_REQUIRING_USER, identity
from worker.github_run_monitor import GitHubMonitorError, GitHubRunMonitor, extract_run_urls, parse_run_url
from worker.github_task_links import TaskRunLinks
from worker.task_dashboard import task_view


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
    args = parser.parse_args()

    try:
        from PySide6.QtCore import Qt, QTimer, QUrl
        from PySide6.QtGui import QDesktopServices, QFont
        from PySide6.QtWidgets import (
            QApplication, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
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
    store = ChatStore(args.db)
    classifier = ChatTaskClassifier(args.ollama_profiles)
    tasks = ChatTaskEngine(store, classifier)
    github_monitor = GitHubRunMonitor(store)
    run_links = TaskRunLinks(store, github_monitor)
    api = create_app(store, token, args.extension_id)
    config = uvicorn.Config(api, host="127.0.0.1", port=args.port,
                            access_log=False, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("GPT Local Worker | Chat → Nachrichten → Aktionen 3.0")
            self.resize(1400, 800)
            self.chats_data = []
            self.tasks_data = []
            self.github_data = []
            self.all_chat_tasks = []
            self.messages_data = []
            self.selected_task = None
            self.selected_message_key = None
            self.selected_chat_identity = None
            self.setObjectName("chatTasksWindow")

            root = QWidget()
            self.setCentralWidget(root)
            layout = QVBoxLayout(root)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(8)

            banner = QLabel("CHATS   →   NACHRICHTEN   →   ANALYSE & AKTIONEN   |   Version 3.0")
            banner.setStyleSheet("font-size: 18px; font-weight: 600; padding: 6px 0;")
            layout.addWidget(banner, 0)
            header = QHBoxLayout()
            self.status = QLabel(
                f"Bridge 127.0.0.1:{args.port} | Verbindungen lokal")
            header.addWidget(self.status, 1)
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

            detail_layout.addWidget(QLabel("MÖGLICHE NÄCHSTE AKTION"))
            self.next_action = QLabel("Nachricht auswählen.")
            self.next_action.setWordWrap(True)
            self.next_action.setObjectName("nextAction")
            detail_layout.addWidget(self.next_action)

            self.analyze_button = QPushButton("Diese letzte Assistentenantwort analysieren")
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
            detail_layout.addWidget(self.proposed_run)
            self.approve_run = QPushButton("Diesen GitHub-Run überwachen")
            self.approve_run.clicked.connect(self.approve_selected_run)
            self.approve_run.setVisible(False)
            detail_layout.addWidget(self.approve_run)
            self.open_run_button = QPushButton("Run auf GitHub öffnen")
            self.open_run_button.clicked.connect(self.open_selected_run)
            self.open_run_button.setVisible(False)
            detail_layout.addWidget(self.open_run_button)

            self.technical_group = QGroupBox("Technische Diagnose")
            self.technical_group.setCheckable(True)
            self.technical_group.setChecked(False)
            technical_layout = QVBoxLayout(self.technical_group)
            self.task_details = QTextEdit()
            self.task_details.setReadOnly(True)
            self.task_details.setFont(QFont("Consolas", 9))
            self.task_details.setMinimumHeight(110)
            technical_layout.addWidget(self.task_details)
            detail_layout.addWidget(self.technical_group)

            self.advanced_github = QGroupBox("GitHub-Runs manuell verwalten")
            self.advanced_github.setCheckable(True)
            self.advanced_github.setChecked(False)
            github_layout = QVBoxLayout(self.advanced_github)
            github_layout.addWidget(QLabel("Zusätzliche GitHub-Actions-Run-URL"))
            self.github_url = QLineEdit()
            self.github_url.setPlaceholderText(
                "https://github.com/OWNER/REPO/actions/runs/123456789")
            github_layout.addWidget(self.github_url)
            github_buttons = QHBoxLayout()
            self.github_watch_button = QPushButton("Run überwachen")
            self.github_watch_button.clicked.connect(self.watch_run)
            github_buttons.addWidget(self.github_watch_button)
            self.github_unwatch_button = QPushButton("Überwachung beenden")
            self.github_unwatch_button.clicked.connect(self.unwatch_run)
            github_buttons.addWidget(self.github_unwatch_button)
            github_layout.addLayout(github_buttons)
            self.github_runs = QListWidget()
            self.github_runs.setMinimumHeight(115)
            github_layout.addWidget(self.github_runs)
            self.github_message = QLabel("Manuelle Überwachung ist optional.")
            self.github_message.setWordWrap(True)
            github_layout.addWidget(self.github_message)
            detail_layout.addWidget(self.advanced_github)
            detail_layout.addStretch(1)
            right_scroll.setWidget(detail_column)
            splitter.addWidget(right_scroll)
            splitter.setSizes([275, 540, 575])
            layout.addWidget(splitter, 1)

            for group in (self.technical_group, self.advanced_github):
                group.toggled.connect(
                    lambda checked, section=group: self.toggle_section(section, checked))
                self.toggle_section(group, False)

            self.model_status = QLabel("Systemstatus: Ollama noch nicht geprüft")
            layout.addWidget(self.model_status, 0)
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
            self.selected_chat_identity = None
            self.selected_message_key = None
            self.refresh()

        def on_message_selected(self, _index):
            item = self.message_list.currentItem()
            if item:
                self.selected_message_key = item.data(Qt.UserRole)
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
                self.selected_message_key = None

            self.messages_data = store.messages(tab) if chat else []
            self.all_chat_tasks = [
                task for task in tasks.ledger.list(
                    {chat["conversation_id"]} if chat else set())
                if chat and task["tab_id"] == tab
            ]
            self.refresh_message_list(changed_chat)
            # Proposals originate only from the latest completed response.
            if (chat and chat["online"] and not chat["generating"]
                    and self.messages_data):
                last = self.messages_data[-1]
                if last["role"] == "assistant" and last["complete"]:
                    latest_id = identity(chat["conversation_id"], last)
                    current = next((task for task in self.all_chat_tasks
                                    if task["task_id"] == latest_id
                                    and task["status"] == "DONE"
                                    and task["action"] == "WAIT_GITHUB_ACTIONS"), None)
                    if current:
                        run_links.propose(current, chat, self.messages_data)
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
            if keys != old_keys:
                self.message_list.blockSignals(True)
                self.message_list.clear()
                for m in self.messages_data:
                    self.message_list.addItem("")
                    self.message_list.item(self.message_list.count() - 1).setData(
                        Qt.UserRole, (m["message_id"], m["sha256"]))
                if not changed_chat and previous in keys:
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
                if not m["complete"]:
                    state = "Wird geschrieben"
                elif m["role"] == "user":
                    state = "Benutzernachricht"
                else:
                    task_id = identity(chat["conversation_id"], m) if chat else ""
                    linked_task = by_id.get(task_id)
                    state = (("Analyse: " + linked_task["status"])
                             if linked_task else "Nicht analysiert")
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
            latest = bool(chat and message and self.messages_data
                          and message == self.messages_data[-1])
            analyze_ok = bool(latest and chat["online"] and not chat["generating"]
                              and message["role"] == "assistant" and message["complete"])
            self.analyze_button.setVisible(analyze_ok)
            self.analyze_button.setEnabled(analyze_ok and
                                           not (task and task["status"] in ("QUEUED", "ANALYZING")))

            link = run_links.status(task["task_id"]) if task else None
            if message is None:
                headline, explanation, step = (
                    "Keine Nachricht", "Wähle einen Chat und dann eine Nachricht.",
                    "Keine Aktion erforderlich.")
            elif message["role"] == "user":
                headline, explanation, step = (
                    "Benutzernachricht", "Benutzernachrichten werden nicht als Arbeitsauftrag klassifiziert.",
                    "Wähle eine ChatGPT-Antwort, um deren Analyse zu sehen.")
            elif not message["complete"]:
                headline, explanation, step = (
                    "ChatGPT schreibt noch", "Unvollständige Antworten werden nicht analysiert.",
                    "Auf Abschluss der Antwort warten.")
            elif not task:
                headline, explanation, step = (
                    "Noch keine Analyse für diese Antwort",
                    "Ältere Antworten werden nicht rückwirkend automatisch analysiert.",
                    "Wähle die neueste Antwort oder prüfe eine bereits analysierte Nachricht.")
            else:
                state = task_view(task, link)
                headline = state["headline"]
                explanation = (
                    f'Ollama: {task["model"] or "Modell ausstehend"}\n'
                    f'Klassifikation: {task["status"]} / {task["action"] or "-"}\n'
                    f'Begründung: {task["reason"] or "-"}')
                step = state["next_step"]
                if not latest and state["can_approve"]:
                    step = ("Historische Antwort: die GitHub-Freigabe ist nur für "
                            "die letzte unveränderte ChatGPT-Antwort möglich.")
            self.overview.setText(headline)
            self.analysis_explanation.setText(explanation)
            self.next_action.setText(step)

            if task:
                state = task_view(task, link)
                self.proposed_run.setText(state["workflow"])
                self.approve_run.setText(state["button"])
                self.approve_run.setVisible(state["can_approve"] and analyze_ok)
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
            self.github_heading.setVisible(bool(link))
            self.proposed_run.setVisible(bool(link))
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
                message = (f'{result} | {state} | {run["name"] or "GitHub Actions"}'
                           f'\n{run["url"]}')
                item = self.github_runs.item(i)
                if item.text() != message:
                    item.setText(message)
            if self.tray is not None:
                for run in self.github_data:
                    if (run["status"] == "completed" and not run["notified"]):
                        self.tray.showMessage(
                            "GitHub Actions: " + (run["conclusion"] or "abgeschlossen"),
                            run["name"] or run["url"],
                            QSystemTrayIcon.Information, 8000)
                        github_monitor.mark_notified(run["url"])

        def open_selected_run(self):
            if not self.selected_task:
                return
            link = run_links.get(self.selected_task["task_id"])
            if not link:
                return
            try:
                canonical = parse_run_url(link["url"]).url
            except GitHubMonitorError:
                return
            QDesktopServices.openUrl(QUrl(canonical))

        def approve_selected_run(self):
            chat, message, task = self.selected_context()
            if not (chat and message and task and message == self.messages_data[-1]
                    and message["role"] == "assistant" and message["complete"]
                    and chat["online"] and not chat["generating"]):
                self.github_message.setText("Freigabe abgelehnt: Nachricht ist nicht die aktuelle abgeschlossene Antwort.")
                return
            link = run_links.get(task["task_id"])
            if not link or link["approved"]:
                return
            try:
                run_links.approve(task["task_id"], expected_url=link["url"])
            except GitHubMonitorError as exc:
                self.github_message.setText("Freigabe abgelehnt: " + str(exc))
                return
            self.github_message.setText("Überwachung für ausgewählte Nachricht freigegeben.")
            self.refresh()

        def watch_run(self):
            try:
                url = github_monitor.watch(self.github_url.text().strip())
            except GitHubMonitorError as exc:
                self.github_message.setText("Ungültiger GitHub-Run-Link: " + str(exc))
                return
            self.github_message.setText("Run wird lesend überwacht: " + url)
            self.github_url.clear()
            self.render_github_runs()

        def unwatch_run(self):
            item = self.github_runs.currentItem()
            if item is None:
                self.github_message.setText("Bitte einen Run auswählen.")
                return
            github_monitor.unwatch(item.data(Qt.UserRole))
            self.github_message.setText("Überwachung beendet.")
            self.render_github_runs()

        def analyze_selected(self):
            chat, message, task = self.selected_context()
            if not (chat and message and self.messages_data
                    and message == self.messages_data[-1]
                    and message["role"] == "assistant" and message["complete"]
                    and chat["online"] and not chat["generating"]):
                return
            if not tasks.enqueue(chat["tab_id"], manual=True):
                self.model_status.setText("Analyse läuft bereits oder Antwort ist nicht abgeschlossen.")
            self.refresh()

        def notify_user_tasks(self):
            if self.tray is None:
                return
            for row in self.all_chat_tasks:
                if (row["status"] == "DONE" and not row["notified"] and
                        row["action"] in ACTIONS_REQUIRING_USER):
                    self.tray.showMessage(
                        "GPT Worker: " + row["title"],
                        "Benutzereingabe erforderlich. Aufgabe in der GUI prüfen.",
                        QSystemTrayIcon.Information, 8000)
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
