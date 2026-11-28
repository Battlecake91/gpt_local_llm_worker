"""PySide6 desktop GUI for opted-in chats and advisory Ollama tasks.

No action modules, GitHub polling, SSH execution, or automatic browser send.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

from worker.chat_sync import ChatStore, create_app
from worker.chat_gui_pairing import (
    PairingConfigError, default_config_dir, load_pairing,
)
from worker.chat_task_classifier import ChatTaskClassifier
from worker.chat_tasks import ChatTaskEngine, ACTIONS_REQUIRING_USER
from worker.github_run_monitor import GitHubMonitorError, GitHubRunMonitor, extract_run_urls
from worker.github_task_links import TaskRunLinks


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
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import (
            QApplication, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow,
            QPushButton, QSplitter, QStyle, QSystemTrayIcon,
            QTextEdit, QVBoxLayout, QWidget,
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
            self.setWindowTitle("GPT Local Worker | Chat- und Aufgabenmonitor")
            self.resize(1400, 800)
            self.chats_data = []
            self.tasks_data = []
            self.github_data = []
            self.setObjectName("chatTasksWindow")

            root = QWidget()
            self.setCentralWidget(root)
            layout = QVBoxLayout(root)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(8)

            banner = QLabel("Aktive Chats, Ollama-Aufgaben und explizite GitHub-Run-Überwachung | "
                            "Nur lesend. Kein SSH oder Auto-Send.")
            layout.addWidget(banner, 0)
            header = QHBoxLayout()
            self.status = QLabel(
                f"Bridge: 127.0.0.1:{args.port} | Extension: {args.extension_id}")
            header.addWidget(self.status, 1)
            copy_button = QPushButton("Bridge-Token kopieren")
            copy_button.clicked.connect(
                lambda: QApplication.clipboard().setText(token))
            header.addWidget(copy_button, 0)
            layout.addLayout(header)

            splitter = QSplitter(Qt.Horizontal)
            chat_column = QWidget()
            chat_layout = QVBoxLayout(chat_column)
            chat_layout.setContentsMargins(0, 0, 0, 0)
            chat_layout.addWidget(QLabel("Überwachte Chats"))
            self.chats = QListWidget()
            self.chats.currentRowChanged.connect(self.render_messages)
            chat_layout.addWidget(self.chats, 1)
            self.analyze_button = QPushButton("Letzte Antwort jetzt analysieren")
            self.analyze_button.clicked.connect(self.analyze_selected)
            self.analyze_button.setEnabled(False)
            chat_layout.addWidget(self.analyze_button)
            self.chat_diagnostic = QLabel("Noch kein Chat ausgewählt.")
            self.chat_diagnostic.setWordWrap(True)
            chat_layout.addWidget(self.chat_diagnostic)
            splitter.addWidget(chat_column)

            messages_column = QWidget()
            messages_layout = QVBoxLayout(messages_column)
            messages_layout.setContentsMargins(0, 0, 0, 0)
            messages_layout.addWidget(QLabel("Synchronisierte Chatnachrichten"))
            self.messages = QTextEdit()
            self.messages.setReadOnly(True)
            self.messages.setFont(QFont("Consolas", 10))
            messages_layout.addWidget(self.messages, 1)
            splitter.addWidget(messages_column)

            tasks_column = QWidget()
            tasks_layout = QVBoxLayout(tasks_column)
            tasks_layout.setContentsMargins(0, 0, 0, 0)
            tasks_layout.addWidget(QLabel("LLM-Aufgaben und Entscheidungen"))
            self.task_list = QListWidget()
            self.task_list.currentRowChanged.connect(self.render_task)
            tasks_layout.addWidget(self.task_list, 1)
            self.task_details = QTextEdit()
            self.task_details.setReadOnly(True)
            self.task_details.setFont(QFont("Consolas", 9))
            self.task_details.setMaximumHeight(220)
            tasks_layout.addWidget(self.task_details)
            self.proposed_run = QLabel("GitHub-Aufgabenzuordnung: keine Auswahl")
            self.proposed_run.setWordWrap(True)
            tasks_layout.addWidget(self.proposed_run)
            self.approve_run = QPushButton("Vorgeschlagenen Run überwachen")
            self.approve_run.setEnabled(False)
            self.approve_run.clicked.connect(self.approve_selected_run)
            tasks_layout.addWidget(self.approve_run)
            tasks_layout.addWidget(QLabel("GitHub Actions: Run-URL explizit hinzufügen"))
            self.github_url = QLineEdit()
            self.github_url.setPlaceholderText(
                "https://github.com/OWNER/REPO/actions/runs/123456789")
            tasks_layout.addWidget(self.github_url)
            github_buttons = QHBoxLayout()
            self.github_watch_button = QPushButton("Run überwachen")
            self.github_watch_button.clicked.connect(self.watch_run)
            github_buttons.addWidget(self.github_watch_button)
            self.github_unwatch_button = QPushButton("Überwachung beenden")
            self.github_unwatch_button.clicked.connect(self.unwatch_run)
            github_buttons.addWidget(self.github_unwatch_button)
            tasks_layout.addLayout(github_buttons)
            self.github_runs = QListWidget()
            self.github_runs.setMinimumHeight(110)
            tasks_layout.addWidget(self.github_runs, 1)
            self.github_message = QLabel(
                "Ohne explizit eingetragene Run-URL erfolgt keine GitHub-Abfrage.")
            self.github_message.setWordWrap(True)
            tasks_layout.addWidget(self.github_message)
            splitter.addWidget(tasks_column)
            splitter.setSizes([300, 700, 400])
            layout.addWidget(splitter, 1)

            self.model_status = QLabel("Ollama: noch nicht geprüft")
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
            visible = {c["conversation_id"] for c in self.chats_data if c["online"]}
            self.tasks_data = tasks.ledger.list(visible)
            active_chat_map = {
                c["tab_id"]: c for c in self.chats_data if c["online"]
            }
            for task in self.tasks_data:
                if task["action"] == "WAIT_GITHUB_ACTIONS" and task["status"] == "DONE":
                    chat = active_chat_map.get(task["tab_id"])
                    if chat is not None:
                        run_links.propose(task, chat, store.messages(chat["tab_id"]))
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
                label = task["title"] or task["action"] or "Analyse läuft"
                display = (
                    f'{task["status"]}: {label[:100]}\n'
                    f'{task["conversation_id"][:18]} | '
                    f'{task["model"] or "LLM ausstehend"}')
                item = self.task_list.item(index)
                if item.text() != display:
                    item.setText(display)
            self.render_task(self.task_list.currentRow())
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
                        "Letzte Antwort: " + current_task["status"] + " / " +
                        (current_task["action"] or "-") +
                        " | Ollama-Run: " +
                        (current_task.get("github_run_url") or "keiner"))
                    if current_task["status"] == "ERROR":
                        info += " | Fehler: " + (current_task["reason"] or "-")
                else:
                    info = "Letzte Antwort noch nicht analysiert."
                info += " | GitHub-Run-Links im Chat: " + str(len(urls))
                if not current_task or current_task["action"] != "WAIT_GITHUB_ACTIONS":
                    info += " | Bei Bedarf 'Letzte Antwort jetzt analysieren' drücken."
            if self.chat_diagnostic.text() != info:
                self.chat_diagnostic.setText(info)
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

        def render_task(self, index):
            if not 0 <= index < len(self.tasks_data):
                if self.task_details.toPlainText():
                    self.task_details.clear()
                self.proposed_run.setText("GitHub-Aufgabenzuordnung: keine Auswahl")
                self.approve_run.setEnabled(False)
                return
            row = self.tasks_data[index]
            link = run_links.status(row["task_id"])
            if link:
                run = link["run"]
                details = (
                    "Run: " + link["url"] + "\n" +
                    ("Bereits freigegeben" if link["approved"] else "Freigabe erforderlich") +
                    (" | " + (run["conclusion"] or run["status"])
                     if run else "")
                )
                self.proposed_run.setText(details)
                self.approve_run.setEnabled(
                    not link["approved"] and row["action"] == "WAIT_GITHUB_ACTIONS")
            else:
                self.proposed_run.setText(
                    "Keine eindeutige GitHub-Run-URL in dieser Antwort."
                    if row["action"] == "WAIT_GITHUB_ACTIONS" else
                    "Keine GitHub-Überwachung vorgeschlagen.")
                self.approve_run.setEnabled(False)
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
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
