"""PySide6 desktop GUI for opted-in chats and advisory Ollama tasks.

No action modules, GitHub polling, SSH execution, or automatic browser send.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import threading
from pathlib import Path

import uvicorn

from worker.chat_sync import ChatStore, create_app
from worker.chat_task_classifier import ChatTaskClassifier
from worker.chat_tasks import ChatTaskEngine, ACTIONS_REQUIRING_USER


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--extension-id", required=True)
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
            QApplication, QHBoxLayout, QLabel, QListWidget, QMainWindow,
            QMessageBox, QPushButton, QSplitter, QStyle, QSystemTrayIcon,
            QTextEdit, QVBoxLayout, QWidget,
        )
    except ImportError:
        print("PySide6 fehlt: py -m pip install -e '.[gui]'", file=sys.stderr)
        return 2

    token = secrets.token_hex(32)
    store = ChatStore(args.db)
    classifier = ChatTaskClassifier(args.ollama_profiles)
    tasks = ChatTaskEngine(store, classifier)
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
            self.setObjectName("chatTasksWindow")

            root = QWidget()
            self.setCentralWidget(root)
            layout = QVBoxLayout(root)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(8)

            banner = QLabel("Aktive Chats und Ollama-Aufgaben | "
                            "Nur Vorschau. Kein GitHub-Polling, SSH oder Auto-Send.")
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
            selected = (self.chats_data[self.chats.currentRow()]["tab_id"]
                        if 0 <= self.chats.currentRow() < len(self.chats_data) else None)
            self.chats_data = store.list()
            self.chats.blockSignals(True)
            self.chats.clear()
            for chat in self.chats_data:
                state = "● LIVE" if chat["online"] else "○ Offline"
                suffix = " | generiert" if chat["generating"] else ""
                self.chats.addItem(
                    f'{state}{suffix} | Tab {chat["tab_id"]}\n{chat["title"][:85]}')
            index = next((i for i, item in enumerate(self.chats_data)
                          if item["tab_id"] == selected),
                         0 if self.chats_data else -1)
            self.chats.setCurrentRow(index)
            self.chats.blockSignals(False)
            self.render_messages(index)

            visible = {c["conversation_id"] for c in self.chats_data if c["online"]}
            self.tasks_data = tasks.ledger.list(visible)
            selected_task = self.task_list.currentItem()
            selected_id = selected_task.data(Qt.UserRole) if selected_task else None
            self.task_list.blockSignals(True)
            self.task_list.clear()
            for task in self.tasks_data:
                label = task["title"] or task["action"] or "Analyse läuft"
                self.task_list.addItem(
                    f'{task["status"]}: {label[:100]}\n'
                    f'{task["conversation_id"][:18]} | {task["model"] or "LLM ausstehend"}')
                self.task_list.item(self.task_list.count()-1).setData(
                    Qt.UserRole, task["task_id"])
            row = next((i for i, item in enumerate(self.tasks_data)
                        if item["task_id"] == selected_id),
                       0 if self.tasks_data else -1)
            self.task_list.setCurrentRow(row)
            self.task_list.blockSignals(False)
            self.render_task(row)
            self.notify_user_tasks()

            try:
                profile, _ = classifier.profiles.load()
                self.model_status.setText(
                    f'Ollama: {profile["name"]} | {profile["model"]} | '
                    f'{profile["url"]} | Warteschlange: {tasks.jobs.qsize()}')
            except Exception as exc:
                self.model_status.setText(
                    "Ollama-Profil: " + type(exc).__name__ +
                    " (Konfiguration prüfen, Modellanalyse eventuell nicht verfügbar)")

        def render_messages(self, index):
            if not 0 <= index < len(self.chats_data):
                self.messages.clear()
                self.analyze_button.setEnabled(False)
                return
            chat = self.chats_data[index]
            records = store.messages(chat["tab_id"])
            self.analyze_button.setEnabled(
                chat["online"] and bool(records) and
                not chat["generating"] and records[-1]["role"] == "assistant"
                and records[-1]["complete"])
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
                self.task_details.clear()
                return
            row = self.tasks_data[index]
            self.task_details.setPlainText(
                "Status: " + row["status"] +
                "\nAktion: " + (row["action"] or "-") +
                "\nTitel: " + (row["title"] or "-") +
                "\nBegründung: " + (row["reason"] or "-") +
                "\nModell: " + (row["model"] or "-") +
                "\nKontext gekürzt: " + ("Ja" if row["context_truncated"] else "Nein") +
                "\n\nHinweis: Nur Klassifikation. Es wird nichts ausgeführt.")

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
            server.should_exit = True
            if self.tray:
                self.tray.hide()
            super().closeEvent(event)

    app = QApplication(sys.argv[:1])
    window = Window()
    window.show()
    if not server.started:
        QMessageBox.information(
            window, "Bridge", "Lokaler Server startet auf Port " + str(args.port) + ".")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
