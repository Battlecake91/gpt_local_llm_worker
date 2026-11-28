"""Persistent advisory task ledger and single-worker Ollama queue.

All tasks are suggestions only: no action dispatcher, GitHub API, SSH, or auto-send.
"""
from __future__ import annotations

import hashlib
import queue
import sqlite3
import threading
import time

from worker.chat_task_classifier import ChatTaskClassifier, TaskDecision

ACTIONS_REQUIRING_USER = frozenset({"USER_INPUT_REQUIRED", "REVIEW_COMMAND"})


def identity(conversation_id: str, msg: dict) -> str:
    return hashlib.sha256((
        conversation_id + "\0" + msg["message_id"] + "\0" + msg["sha256"]
    ).encode("utf-8")).hexdigest()


class TaskLedger:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        with self.store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS chat_tasks (
                task_id TEXT PRIMARY KEY,
                tab_id INTEGER NOT NULL,
                conversation_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                answer_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                action TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                truncated INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL,
                notified INTEGER NOT NULL DEFAULT 0,
                github_run_url TEXT
            )""")
            columns = {column[1] for column in db.execute(
                "PRAGMA table_info(chat_tasks)")}
            if "github_run_url" not in columns:
                db.execute("ALTER TABLE chat_tasks ADD COLUMN github_run_url TEXT")
            # A GUI restart must not leave ANALYZING as a permanent ghost.
            db.execute("""UPDATE chat_tasks SET status='ERROR',
                reason='analysis_interrupted', updated_at=?
                WHERE status IN ('QUEUED','ANALYZING')""", (time.time(),))

    def begin(self, tab_id: int, conversation_id: str, msg: dict) -> bool:
        task_id = identity(conversation_id, msg)
        with self.lock, self.store.connect() as db:
            exists = db.execute(
                "SELECT status FROM chat_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if exists:
                return False
            db.execute("""INSERT INTO chat_tasks (
                task_id,tab_id,conversation_id,message_id,answer_sha256,
                status,updated_at) VALUES (?,?,?,?,?,'QUEUED',?)""",
                (task_id, tab_id, conversation_id, msg["message_id"],
                 msg["sha256"], time.time()))
        return True

    def retry(self, tab_id: int, conversation_id: str, msg: dict) -> bool:
        task_id = identity(conversation_id, msg)
        with self.lock, self.store.connect() as db:
            exists = db.execute(
                "SELECT status FROM chat_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if not exists:
                return self.begin(tab_id, conversation_id, msg)
            if exists[0] in ("QUEUED", "ANALYZING"):
                return False
            db.execute("""UPDATE chat_tasks SET status='QUEUED', action='',
                title='', reason='', model='', truncated=0, github_run_url=NULL,
                updated_at=?,
                notified=0 WHERE task_id=?""", (time.time(), task_id))
        return True

    def update(self, task_id: str, status: str, decision: TaskDecision | None = None,
               error: str = ""):
        with self.lock, self.store.connect() as db:
            db.execute("""UPDATE chat_tasks SET status=?, action=?, title=?,
                reason=?, model=?, truncated=?, github_run_url=?,
                updated_at=? WHERE task_id=?""",
                (status, decision.action if decision else "",
                 decision.title if decision else "",
                 (decision.reason if decision else error)[:400],
                 decision.model if decision else "",
                 int(decision.context_truncated) if decision else 0,
                 decision.github_run_url if decision else None,
                 time.time(), task_id))

    def list(self, active_conversations: set[str] | None = None):
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT task_id,tab_id,conversation_id,
                status,action,title,reason,model,truncated,updated_at,notified,
                github_run_url FROM chat_tasks ORDER BY rowid DESC LIMIT 300""").fetchall()
        result = [{
            "task_id": r[0], "tab_id": r[1], "conversation_id": r[2],
            "status": r[3], "action": r[4], "title": r[5],
            "reason": r[6], "model": r[7], "context_truncated": bool(r[8]),
            "updated_at": r[9], "notified": bool(r[10]),
            "github_run_url": r[11]
        } for r in rows]
        if active_conversations is not None:
            result = [r for r in result if r["conversation_id"] in active_conversations]
        return result

    def mark_notified(self, task_id: str):
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE chat_tasks SET notified=1 WHERE task_id=?", (task_id,))


class ChatTaskEngine:
    def __init__(self, store, classifier: ChatTaskClassifier, *, auto_enabled: bool = True):
        self.store = store
        self.classifier = classifier
        self.ledger = TaskLedger(store)
        self.auto_enabled = auto_enabled
        self.seen: dict[tuple[int, str], str] = {}
        self.generating_seen: set[tuple[int, str]] = set()
        self.jobs: queue.Queue[tuple[int, str, str, list[dict]]] = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="ChatOllamaClassifier")
        self.thread.start()

    def latest(self, tab_id: int):
        chats = [c for c in self.store.list() if c["tab_id"] == tab_id and c["online"]]
        if not chats:
            return None
        chat = chats[0]
        messages = self.store.messages(tab_id)
        if (not messages or chat["generating"] or
                messages[-1]["role"] != "assistant" or not messages[-1]["complete"]):
            return None
        return chat, messages

    def enqueue(self, tab_id: int, *, manual: bool = False) -> bool:
        latest = self.latest(tab_id)
        if not latest:
            return False
        chat, messages = latest
        msg = messages[-1]
        task_id = identity(chat["conversation_id"], msg)
        if manual:
            queued = self.ledger.retry(tab_id, chat["conversation_id"], msg)
        else:
            queued = self.ledger.begin(tab_id, chat["conversation_id"], msg)
        if queued:
            self.jobs.put((tab_id, chat["conversation_id"], task_id, messages))
        return queued

    def tick(self):
        """GUI timer calls this; inference runs strictly on a different thread."""
        if not self.auto_enabled:
            return
        online = [c for c in self.store.list() if c["online"]]
        active_keys = {(c["tab_id"], c["conversation_id"]) for c in online}
        for key in tuple(self.seen):
            if key not in active_keys:
                del self.seen[key]
        self.generating_seen.intersection_update(active_keys)
        for chat in online:
            key = (chat["tab_id"], chat["conversation_id"])
            if chat["generating"]:
                self.generating_seen.add(key)
            latest = self.latest(chat["tab_id"])
            if not latest:
                continue
            _, messages = latest
            msg = messages[-1]
            task_id = identity(chat["conversation_id"], msg)
            if key not in self.seen:
                self.seen[key] = task_id
                if key in self.generating_seen:
                    # The worker actually observed this answer being generated.
                    # Do not mistakenly baseline its first completed snapshot.
                    self.generating_seen.discard(key)
                    self.enqueue(chat["tab_id"])
                continue
            self.generating_seen.discard(key)
            if self.seen[key] == task_id:
                continue
            self.seen[key] = task_id
            self.enqueue(chat["tab_id"])

    def _still_current(self, tab_id: int, conversation_id: str, task_id: str) -> bool:
        latest = self.latest(tab_id)
        return bool(latest and latest[0]["conversation_id"] == conversation_id and
                    identity(conversation_id, latest[1][-1]) == task_id)

    def _run(self):
        while not self.stop_event.is_set():
            try:
                tab_id, conversation_id, task_id, messages = self.jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if not self._still_current(tab_id, conversation_id, task_id):
                    self.ledger.update(task_id, "STALE", error="chat_closed_or_changed")
                    continue
                self.ledger.update(task_id, "ANALYZING")
                try:
                    decision = self.classifier.classify(messages)
                except Exception as exc:
                    # No raw prompt text or secrets in persisted error details.
                    self.ledger.update(task_id, "ERROR", error=(
                        str(exc) if type(exc).__name__ in
                        {"ClassificationError", "AnalysisError"} else
                        "unexpected_classifier_failure"))
                    continue
                if not self._still_current(tab_id, conversation_id, task_id):
                    self.ledger.update(task_id, "STALE", error="chat_closed_or_changed")
                else:
                    self.ledger.update(task_id, "DONE", decision)
            finally:
                self.jobs.task_done()

    def shutdown(self):
        self.stop_event.set()
        # The test fixture must not delete SQLite while its worker is still
        # finishing a queued classification. Bound the wait for GUI shutdown;
        # a real remote Ollama request can take longer and remains daemonized.
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)
