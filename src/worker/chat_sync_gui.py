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
from worker.task_provenance import explain_chain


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
            self.setWindowTitle("GPT Local Worker | Arbeitsübersicht 2.0")
            self.resize(1400, 800)
            self.chats_data = []
            self.tasks_data = []
            self.github_data = []
            self.all_chat_tasks = []
            self.setObjectName("chatTasksWindow")

            root = QWidget()
            self.setCentralWidget(root)
            layout = QVBoxLayout(root)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(8)

            banner = QLabel("GPT LOCAL WORKER   |   Arbeitsübersicht 2.0")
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
            chat_column = QWidget()
            chat_layout = QVBoxLayout(chat_column)
            chat_layout.setContentsMargins(0, 0, 0, 0)
            chat_layout.addWidget(QLabel("CHATS"))
            self.chats = QListWidget()
            self.chats.setObjectName("activeChatList")
            self.chats.currentRowChanged.connect(self.refresh)
            chat_layout.addWidget(self.chats, 1)
            self.analyze_button = QPushButton("Letzte Antwort neu analysieren")
            self.analyze_button.clicked.connect(self.analyze_selected)
            self.analyze_button.setEnabled(False)
            chat_layout.addWidget(self.analyze_button)
            self.chat_diagnostic = QLabel("Noch kein Chat ausgewählt.")
            self.chat_diagnostic.setObjectName("chatDiagnostic")
            self.chat_diagnostic.setWordWrap(True)
            self.chat_diagnostic.setVisible(False)
            splitter.addWidget(chat_column)

            right_scroll = QScrollArea()
            right_scroll.setWidgetResizable(True)
            right_scroll.setFrameShape(QScrollArea.NoFrame)
            detail_column = QWidget()
            detail_layout = QVBoxLayout(detail_column)
            detail_layout.setContentsMargins(8, 0, 4, 8)
            detail_layout.setSpacing(10)

            detail_layout.addWidget(QLabel("AKTUELLER ARBEITSVORGANG"))
            self.overview = QLabel("Chat auswählen, um die aktuelle Aufgabe zu sehen.")
            self.overview.setObjectName("taskOverview")
            self.overview.setWordWrap(True)
            self.overview.setMinimumHeight(60)
            detail_layout.addWidget(self.overview)
            detail_layout.addWidget(QLabel("WOHER KOMMT DIESER STATUS?"))
            self.provenance_rows = {}
            for key, heading in (
                ("source", "1  CHATGPT-QUELLE"),
                ("analysis", "2  OLLAMA-ENTSCHEIDUNG"),
                ("selection", "3  GITHUB-RUN-ZUORDNUNG"),
                ("consent", "4  DEINE FREIGABE"),
                ("outcome", "5  TATSÄCHLICHES ERGEBNIS"),
            ):
                stage = QLabel(heading)
                stage.setWordWrap(True)
                stage.setObjectName("provenance_" + key)
                stage.setTextInteractionFlags(Qt.TextSelectableByMouse)
                stage.setStyleSheet(
                    "padding: 9px 12px; border-left: 3px solid palette(highlight); "
                    "background: palette(alternate-base);")
                detail_layout.addWidget(stage)
                self.provenance_rows[key] = (heading, stage)
            self.provenance_warning = QLabel("")
            self.provenance_warning.setWordWrap(True)
            self.provenance_warning.setVisible(False)
            detail_layout.addWidget(self.provenance_warning)
            detail_layout.addWidget(QLabel("WAS IST JETZT ZU TUN?"))
            self.next_action = QLabel("Keine Aktion erforderlich.")
            self.next_action.setWordWrap(True)
            self.next_action.setObjectName("nextAction")
            self.next_action.setStyleSheet(
                "QLabel#nextAction { padding: 10px; border: 1px solid palette(mid); "
                "border-radius: 6px; }")
            detail_layout.addWidget(self.next_action)
            self.overview.setStyleSheet(
                "QLabel#taskOverview { padding: 12px; border: 1px solid "
                "palette(mid); border-radius: 6px; background: "
                "palette(alternate-base); font-size: 14px; font-weight: 600; }")

            self.history_toggle = QGroupBox("Ältere Aufgaben dieses Chats anzeigen")
            self.history_toggle.setCheckable(True)
            self.history_toggle.setChecked(False)
            history_layout = QVBoxLayout(self.history_toggle)
            self.task_list = QListWidget()
            self.task_list.setObjectName("chatTaskList")
            self.task_list.setMaximumHeight(220)
            self.task_list.currentRowChanged.connect(self.render_task)
            history_layout.addWidget(self.task_list)
            detail_layout.addWidget(self.history_toggle)
            self.history_toggle.toggled.connect(self.on_history_toggled)
            self.toggle_section(self.history_toggle, False)

            detail_layout.addWidget(QLabel("GITHUB-RUN / DIREKTER LINK"))
            self.proposed_run = QLabel("Kein GitHub-Workflow für diesen Chat.")
            self.proposed_run.setObjectName("workflowSummary")
            self.proposed_run.setWordWrap(True)
            self.proposed_run.setTextInteractionFlags(Qt.TextSelectableByMouse)
            detail_layout.addWidget(self.proposed_run)
            self.last_run_summary = QLabel("")
            self.last_run_summary.setWordWrap(True)
            self.last_run_summary.setObjectName("lastApprovedRun")
            self.last_run_summary.setVisible(False)
            detail_layout.addWidget(self.last_run_summary)
            self.approve_run = QPushButton("Diesen Workflow überwachen")
            self.approve_run.setEnabled(False)
            self.approve_run.clicked.connect(self.approve_selected_run)
            detail_layout.addWidget(self.approve_run)
            self.open_run_button = QPushButton("Run auf GitHub öffnen")
            self.open_run_button.clicked.connect(self.open_selected_run)
            self.open_run_button.setVisible(False)
            detail_layout.addWidget(self.open_run_button)

            self.technical_group = QGroupBox("Diagnose: Ollama, Chat-Sync und Fehlermeldungen")
            self.technical_group.setCheckable(True)
            self.technical_group.setChecked(False)
            technical_layout = QVBoxLayout(self.technical_group)
            self.task_details = QTextEdit()
            self.task_details.setReadOnly(True)
            self.task_details.setFont(QFont("Consolas", 9))
            self.task_details.setMinimumHeight(120)
            technical_layout.addWidget(self.task_details)
            technical_layout.addWidget(self.chat_diagnostic)
            detail_layout.addWidget(self.technical_group)

            self.chat_text_group = QGroupBox("Vollständiger Chatverlauf")
            self.chat_text_group.setCheckable(True)
            self.chat_text_group.setChecked(False)
            chat_text_layout = QVBoxLayout(self.chat_text_group)
            self.messages = QTextEdit()
            self.messages.setReadOnly(True)
            self.messages.setFont(QFont("Consolas", 10))
            self.messages.setMinimumHeight(220)
            chat_text_layout.addWidget(self.messages)
            detail_layout.addWidget(self.chat_text_group)

            self.advanced_github = QGroupBox("Weitere GitHub-Runs manuell verwalten")
            self.advanced_github.setCheckable(True)
            self.advanced_github.setChecked(False)
            github_layout = QVBoxLayout(self.advanced_github)
            github_layout.addWidget(QLabel("Zusätzlichen GitHub-Actions-Run eintragen"))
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
            self.github_message = QLabel("Keine manuellen Eingaben erforderlich, wenn Ollama einen Run erkennt.")
            self.github_message.setWordWrap(True)
            github_layout.addWidget(self.github_message)
            detail_layout.addWidget(self.advanced_github)
            detail_layout.addStretch(1)

            right_scroll.setWidget(detail_column)
            splitter.addWidget(right_scroll)
            splitter.setSizes([330, 990])
            layout.addWidget(splitter, 1)

            # Collapsed sections consume just the header, leaving the task
            # and its GitHub action visible without scrolling.
            for group in (self.technical_group, self.chat_text_group,
                          self.advanced_github):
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
            if checked and section is self.chat_text_group:
                self.render_messages(self.chats.currentRow())

        def on_history_toggled(self, checked):
            self.toggle_section(self.history_toggle, checked)
            self.refresh()

        def refresh(self):
            tasks.tick()
            self.chats_data = sorted(store.list(), key=lambda chat: chat["tab_id"])
            desired_chat_ids = [row["tab_id"] for row in self.chats_data]
            current_chat_ids = [
                self.chats.item(i).data(Qt.UserRole)
                for i in range(self.chats.count())
            ]
            selected_chat = self.chats.currentItem()
            selected_tab_id = (selected_chat.data(Qt.UserRole)
                               if selected_chat else None)
            if current_chat_ids != desired_chat_ids:
                # Rebuild only when tabs genuinely appear/disappear/reorder.
                # Rebuilding every 1.5s destroys text selection and list focus.
                self.chats.blockSignals(True)
                self.chats.clear()
                for chat in self.chats_data:
                    self.chats.addItem("")
                    self.chats.item(self.chats.count() - 1).setData(
                        Qt.UserRole, chat["tab_id"])
                target = (desired_chat_ids.index(selected_tab_id)
                          if selected_tab_id in desired_chat_ids
                          else 0 if desired_chat_ids else -1)
                self.chats.setCurrentRow(target)
                self.chats.blockSignals(False)
            elif self.chats.currentRow() < 0 and self.chats.count():
                self.chats.setCurrentRow(0)
            for index, chat in enumerate(self.chats_data):
                state = "● LIVE" if chat["online"] else "○ Offline"
                suffix = " | generiert" if chat["generating"] else ""
                label = f'{state}{suffix} | Tab {chat["tab_id"]}\n{chat["title"][:85]}'
                item = self.chats.item(index)
                if item.text() != label:
                    item.setText(label)
            selected = self.chats.currentItem()
            selected_tab = selected.data(Qt.UserRole) if selected else None
            selected_chat = next(
                (chat for chat in self.chats_data
                 if chat["tab_id"] == selected_tab), None)
            visible = {selected_chat["conversation_id"]} if selected_chat and selected_chat["online"] else set()
            self.all_chat_tasks = [
                task for task in tasks.ledger.list(visible)
                if task["tab_id"] == selected_tab
            ]
            # TaskLedger.list() is ordered newest first. The default view
            # shows one relevant task, never an unbounded pile of old results.
            self.tasks_data = (self.all_chat_tasks
                               if self.history_toggle.isChecked()
                               else self.all_chat_tasks[:1])
            if selected_chat is not None and selected_chat["online"] and not selected_chat["generating"]:
                # Only the latest answer can be approved. Fetch the chat once,
                # not once per historical task during every Qt refresh.
                records = store.messages(selected_tab)
                if records and records[-1]["role"] == "assistant" and records[-1]["complete"]:
                    latest_task_id = identity(selected_chat["conversation_id"], records[-1])
                    current_task = next((
                        task for task in self.tasks_data
                        if task["task_id"] == latest_task_id
                        and task["action"] == "WAIT_GITHUB_ACTIONS"
                        and task["status"] == "DONE"
                    ), None)
                    if current_task is not None:
                        run_links.propose(current_task, selected_chat, records)
            desired_task_ids = [row["task_id"] for row in self.tasks_data]
            current_task_ids = [
                self.task_list.item(i).data(Qt.UserRole)
                for i in range(self.task_list.count())
            ]
            selected_task = self.task_list.currentItem()
            selected_task_id = (selected_task.data(Qt.UserRole)
                                if selected_task else None)
            if current_task_ids != desired_task_ids:
                self.task_list.blockSignals(True)
                self.task_list.clear()
                for row in self.tasks_data:
                    self.task_list.addItem("")
                    self.task_list.item(self.task_list.count() - 1).setData(
                        Qt.UserRole, row["task_id"])
                target = (desired_task_ids.index(selected_task_id)
                          if selected_task_id in desired_task_ids
                          else 0 if desired_task_ids else -1)
                self.task_list.setCurrentRow(target)
                self.task_list.blockSignals(False)
            elif self.task_list.currentRow() < 0 and self.task_list.count():
                self.task_list.setCurrentRow(0)
            for index, task in enumerate(self.tasks_data):
                label = task["title"] or "Analyse läuft"
                state = {
                    "QUEUED": "Vorgemerkt", "ANALYZING": "Analysiert gerade",
                    "DONE": "Analysiert", "ERROR": "Fehler",
                    "STALE": "Veraltet"
                }.get(task["status"], task["status"])
                display = f'{state}  |  {label[:100]}'
                item = self.task_list.item(index)
                if item.text() != display:
                    item.setText(display)
            self.render_task(self.task_list.currentRow())
            if selected_chat and selected_chat["online"]:
                self.render_recent_run(selected_chat["conversation_id"])
            else:
                self.last_run_summary.setVisible(False)
            self.render_messages(self.chats.currentRow())
            self.render_github_runs()
            self.notify_user_tasks()

            try:
                profile, _ = classifier.profiles.load()
                model_line = (
                    f'Ollama: {profile["name"]} | {profile["model"]} | '
                    f'{profile["url"]} | Warteschlange: {tasks.jobs.qsize()}')
            except Exception as exc:
                model_line = (
                    "Ollama-Profil: " + type(exc).__name__ +
                    " (Konfiguration prüfen, Modellanalyse eventuell nicht verfügbar)")
            if self.model_status.text() != model_line:
                self.model_status.setText(model_line)

        def render_messages(self, index):
            if not 0 <= index < len(self.chats_data):
                if self.messages.toPlainText():
                    self.messages.clear()
                self.analyze_button.setEnabled(False)
                self.chat_diagnostic.setText("Kein aktiver Chat ausgewählt.")
                return
            chat = self.chats_data[index]
            records = store.messages(chat["tab_id"])
            can_analyze = (
                chat["online"] and bool(records) and
                not chat["generating"] and records[-1]["role"] == "assistant"
                and records[-1]["complete"])
            self.analyze_button.setEnabled(can_analyze)
            if chat["generating"]:
                info = "Antwort wird noch generiert."
            elif not can_analyze:
                info = "Keine abgeschlossene Assistentenantwort zur Analyse."
            else:
                from worker.chat_tasks import identity
                current_id = identity(chat["conversation_id"], records[-1])
                current_task = next(
                    (task for task in self.tasks_data
                     if task["task_id"] == current_id), None)
                urls = sorted({
                    url for record in records if record["role"] == "assistant"
                    for url in extract_run_urls(record["text"])
                })
                if current_task:
                    info = (
                        "Klassifikation: " + current_task["status"] + " / " +
                        (current_task["action"] or "-") +
                        " | Ollama-Run: " +
                        (current_task.get("github_run_url") or "keiner"))
                    if current_task["status"] == "ERROR":
                        info += " | Fehler: " + (current_task["reason"] or "-")
                else:
                    info = "Letzte Antwort noch nicht analysiert."
                info += " | Run-Links: " + str(len(urls))
                if not current_task or current_task["action"] != "WAIT_GITHUB_ACTIONS":
                    info += " | Bei Bedarf 'Letzte Antwort jetzt analysieren' drücken."
            if self.chat_diagnostic.text() != info:
                self.chat_diagnostic.setText(info)
            if not self.chat_text_group.isChecked():
                # QTextEdit.setPlainText() for a long ChatGPT history can block
                # Qt for seconds; never populate a collapsed diagnostic view.
                return
            scroll = self.messages.verticalScrollBar()
            pos = scroll.value()
            output = "\n\n".join(
                f'===== {m["role"].upper()} #{m["ordinal"] + 1}' +
                (" [noch nicht abgeschlossen]" if not m["complete"] else "") +
                f' =====\n{m["text"]}'
                for m in records)
            if self.messages.toPlainText() != output:
                self.messages.setPlainText(output)
                scroll.setValue(pos)

        def render_provenance(self, task, link):
            selected = self.chats.currentRow()
            chat = (self.chats_data[selected]
                    if 0 <= selected < len(self.chats_data) else None)
            messages = store.messages(chat["tab_id"]) if chat else []
            trace = explain_chain(chat, task, messages, link)
            for key, (heading, label) in self.provenance_rows.items():
                display = heading + "\n" + trace[key]
                if label.text() != display:
                    label.setText(display)
            warning = trace["warning"]
            self.provenance_warning.setText("Quelle: " + warning if warning else "")
            self.provenance_warning.setVisible(bool(warning))

        def render_task(self, index):
            if not 0 <= index < len(self.tasks_data):
                if self.task_details.toPlainText():
                    self.task_details.clear()
                self.proposed_run.setText("Kein GitHub-Workflow vorgeschlagen.")
                empty = task_view(None, None)
                self.overview.setText(empty["headline"] + "\n" + empty["description"])
                self.next_action.setText(empty["next_step"])
                self.proposed_run.setText(empty["workflow"])
                self.approve_run.setEnabled(False)
                self.approve_run.setText(empty["button"])
                self.approve_run.setVisible(False)
                self.open_run_button.setVisible(False)
                self.render_provenance(None, None)
                return
            row = self.tasks_data[index]
            link = run_links.status(row["task_id"])
            state = task_view(row, link)
            self.overview.setText(state["headline"] + "\n" + state["description"])
            self.next_action.setText(state["next_step"])
            self.proposed_run.setText(state["workflow"])
            self.approve_run.setText(state["button"])
            self.approve_run.setEnabled(state["can_approve"])
            self.approve_run.setVisible(state["can_approve"])
            self.open_run_button.setVisible(bool(state["url"]))
            self.render_provenance(row, link)
            detail = (
                "Status: " + row["status"] +
                "\nAktion: " + (row["action"] or "-") +
                "\nTitel: " + (row["title"] or "-") +
                "\nBegründung: " + (row["reason"] or "-") +
                "\nModell: " + (row["model"] or "-") +
                "\nOllama GitHub-Run: " + (row.get("github_run_url") or "-") +
                "\nKontext gekürzt: " + ("Ja" if row["context_truncated"] else "Nein") +
                "\n\nHinweis: Nur Klassifikation. Es wird nichts ausgeführt.")
            if self.task_details.toPlainText() != detail:
                cursor = self.task_details.textCursor()
                start, end = cursor.selectionStart(), cursor.selectionEnd()
                scroll = self.task_details.verticalScrollBar()
                old_scroll = scroll.value()
                self.task_details.setPlainText(detail)
                # Preserve an existing selection if the refreshed text still
                # contains the same character offsets (e.g. minor status edit).
                if start != end and end <= len(detail):
                    cursor = self.task_details.textCursor()
                    cursor.setPosition(start)
                    from PySide6.QtGui import QTextCursor
                    cursor.setPosition(end, QTextCursor.KeepAnchor)
                    self.task_details.setTextCursor(cursor)
                scroll.setValue(old_scroll)

        def render_recent_run(self, conversation_id):
            # Keep a verified, already-approved result visible even after
            # subsequent ChatGPT answers create new Ollama task records.
            current = (self.tasks_data[self.task_list.currentRow()]
                       if 0 <= self.task_list.currentRow() < len(self.tasks_data)
                       else None)
            if current is not None and run_links.get(current["task_id"]):
                self.last_run_summary.setVisible(False)
                return
            linked = run_links.latest_approved_for_conversation(conversation_id)
            if not linked:
                self.last_run_summary.setVisible(False)
                return
            run = linked["run"]
            status = (run["conclusion"] or run["status"]).upper() if run else "NICHT ABGEFRAGT"
            summary = (
                "FRÜHERER VORGANG IN DIESEM CHAT (nicht die aktuelle Antwort)\n"
                + "Damals freigegebener GitHub-Run: " + linked["url"]
                + "\nTatsächlicher Monitorstatus: " + status
            )
            if self.last_run_summary.text() != summary:
                self.last_run_summary.setText(summary)
            self.last_run_summary.setVisible(True)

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
            current = self.task_list.currentRow()
            if not 0 <= current < len(self.tasks_data):
                return
            link = run_links.get(self.tasks_data[current]["task_id"])
            if link is None:
                return
            try:
                canonical = parse_run_url(link["url"]).url
            except GitHubMonitorError:
                return
            QDesktopServices.openUrl(QUrl(canonical))

        def approve_selected_run(self):
            selected = self.task_list.currentRow()
            if not 0 <= selected < len(self.tasks_data):
                return
            task = self.tasks_data[selected]
            link = run_links.get(task["task_id"])
            if not link or link["approved"]:
                return
            try:
                url = run_links.approve(task["task_id"], expected_url=link["url"])
            except GitHubMonitorError as exc:
                self.github_message.setText("Freigabe abgelehnt: " + str(exc))
                return
            self.github_message.setText(
                "GitHub-Run für die ausgewählte Chat-Aufgabe freigegeben: " + url)
            self.render_task(selected)
            self.render_github_runs()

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
            idx = self.chats.currentRow()
            if not 0 <= idx < len(self.chats_data):
                return
            tab_id = self.chats_data[idx]["tab_id"]
            accepted = tasks.enqueue(tab_id, manual=True)
            if not accepted:
                self.model_status.setText(
                    "Letzte Antwort nicht abgeschlossen oder Analyse läuft bereits.")
            self.refresh()

        def notify_user_tasks(self):
            if self.tray is None:
                return
            for row in self.tasks_data:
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
