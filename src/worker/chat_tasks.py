"""Persistent advisory task ledger and single-worker Ollama queue.

All tasks are suggestions only: no action dispatcher, GitHub API, SSH, or auto-send.
"""
from __future__ import annotations

import hashlib
import json
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import asdict

from worker.chat_task_classifier import ChatTaskClassifier, TaskDecision, completed_ci, pending_ci
from worker.chat_sync import STALE_SECONDS

ACTIONS_REQUIRING_USER = frozenset({"USER_INPUT_REQUIRED", "REVIEW_COMMAND", "CONTINUE_REQUIRED"})


def identity(conversation_id: str, msg: dict) -> str:
    return hashlib.sha256((
        conversation_id + "\0" + msg["message_id"] + "\0" + msg["sha256"]
    ).encode("utf-8")).hexdigest()


class TaskLedger:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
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
            if "analysis_details" not in columns:
                db.execute("ALTER TABLE chat_tasks ADD COLUMN analysis_details TEXT NOT NULL DEFAULT '{}'")
            if "answer_text" not in columns:
                db.execute("ALTER TABLE chat_tasks ADD COLUMN answer_text TEXT")
            if "acknowledged" not in columns:
                db.execute("ALTER TABLE chat_tasks ADD COLUMN acknowledged INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE chat_tasks SET acknowledged=1 WHERE notified=1")
            if "chat_title" not in columns:
                db.execute("ALTER TABLE chat_tasks ADD COLUMN chat_title TEXT NOT NULL DEFAULT ''")
                db.execute("""UPDATE chat_tasks SET chat_title=COALESCE((
                    SELECT c.title FROM chats c WHERE c.conversation_id=chat_tasks.conversation_id
                      AND trim(c.title)<>''
                    ORDER BY c.updated_at DESC LIMIT 1
                ), '')""")
            # A GUI restart must not leave ANALYZING as a permanent ghost.
            db.execute("""UPDATE chat_tasks SET status='ERROR',
                reason='analysis_interrupted', updated_at=?
                WHERE status IN ('QUEUED','ANALYZING')""", (time.time(),))

    def begin(self, tab_id: int, conversation_id: str, msg: dict) -> bool:
        with self.lock, self.store.connect() as db:
            return self.insert(db, tab_id, conversation_id, msg)

    @staticmethod
    def insert(db, tab_id: int, conversation_id: str, msg: dict) -> bool:
        cursor = db.execute("""INSERT OR IGNORE INTO chat_tasks (
            task_id,tab_id,conversation_id,message_id,answer_sha256,
            status,updated_at,answer_text,chat_title)
            VALUES (?,?,?,?,?,'QUEUED',?,?,COALESCE((
                SELECT title FROM chats WHERE tab_id=? AND conversation_id=?
            ), ''))""",
            (identity(conversation_id, msg), tab_id, conversation_id, msg["message_id"],
             msg["sha256"], time.time(), msg["text"], tab_id, conversation_id))
        return cursor.rowcount == 1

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
                analysis_details='{}', updated_at=?, tab_id=?, answer_text=?,
                notified=0, acknowledged=0 WHERE task_id=?""", (time.time(), tab_id, msg["text"], task_id))
            db.execute("DELETE FROM task_github_pull_results WHERE task_id=?", (task_id,))
        return True

    def update(self, task_id: str, status: str, decision: TaskDecision | None = None,
               error: str = ""):
        with self.lock, self.store.connect() as db:
            self.write(db, task_id, status, decision, error)

    @staticmethod
    def write(db, task_id: str, status: str, decision: TaskDecision | None = None, error: str = ""):
        analysis = asdict(decision) if decision else {}
        for key in ("action", "title", "reason", "model", "context_truncated", "github_run_url"):
            analysis.pop(key, None)
        db.execute("""UPDATE chat_tasks SET status=?, action=?, title=?,
            reason=?, model=?, truncated=?, github_run_url=?,
            chat_title=COALESCE((
                SELECT c.title FROM chats c WHERE c.tab_id=chat_tasks.tab_id
                  AND c.conversation_id=chat_tasks.conversation_id AND trim(c.title)<>''
            ), chat_title),
            analysis_details=?, updated_at=? WHERE task_id=?""",
            (status, decision.action if decision else "",
             decision.title if decision else "",
             (decision.reason if decision else error)[:400],
             decision.model if decision else "",
             int(decision.context_truncated) if decision else 0,
             decision.github_run_url if decision else None,
             json.dumps(analysis, ensure_ascii=False), time.time(), task_id))

    def list(self, active_conversations: set[str] | None = None):
        if active_conversations == set():
            return []
        params = tuple(sorted(active_conversations or ()))
        where = (" WHERE conversation_id IN (" + ",".join("?" for _ in params) + ")"
                 if params else "")
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT task_id,tab_id,conversation_id,
                status,action,title,reason,model,truncated,updated_at,notified,
                github_run_url,message_id,analysis_details FROM chat_tasks""" +
                where + " ORDER BY rowid DESC" + ("" if params else " LIMIT 300"),
                params).fetchall()
        return [{
            "task_id": r[0], "tab_id": r[1], "conversation_id": r[2],
            "status": r[3], "action": r[4], "title": r[5],
            "reason": r[6], "model": r[7], "context_truncated": bool(r[8]),
            "updated_at": r[9], "notified": bool(r[10]),
            "github_run_url": r[11], "message_id": r[12], **json.loads(r[13]),
        } for r in rows]

    def mark_notified(self, task_id: str):
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE chat_tasks SET notified=1 WHERE task_id=?", (task_id,))

    def pending_user_actions(self) -> list[dict]:
        actions = sorted(ACTIONS_REQUIRING_USER)
        placeholders = ",".join("?" for _ in actions)
        with self.lock, self.store.connect() as db:
            rows = db.execute(f"""SELECT t.task_id,t.action,t.title,t.reason,t.notified,
                t.analysis_details,COALESCE(NULLIF(trim(c.title),''),t.chat_title),t.conversation_id,
                EXISTS (SELECT 1 FROM messages m WHERE m.tab_id=c.tab_id
                    AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)
                    AND m.message_id=t.message_id AND m.sha256=t.answer_sha256)
                FROM chat_tasks t
                LEFT JOIN chats c ON c.tab_id=t.tab_id AND c.conversation_id=t.conversation_id
                WHERE t.status='DONE' AND t.acknowledged=0 AND t.action IN ({placeholders})
                ORDER BY t.rowid DESC""", actions).fetchall()
        return [{
            **json.loads(row[5]), "task_id": row[0], "action": row[1], "title": row[2],
            "reason": row[3], "notified": bool(row[4]), "chat_title": row[6],
            "conversation_id": row[7],
            "current": bool(row[8]),
        } for row in rows]

    def acknowledge_user_action(self, task_id: str):
        self.acknowledge_user_actions([task_id])

    def acknowledge_user_actions(self, task_ids: list[str]):
        with self.lock, self.store.connect() as db:
            db.executemany("UPDATE chat_tasks SET acknowledged=1 WHERE task_id=?", ((key,) for key in task_ids))

    def repair_current_ci_tasks(self):
        """Repair already classified live replies while retaining their identity."""
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT DISTINCT t.task_id,t.action,m.text,u.text FROM chat_tasks t
                JOIN chats c ON c.conversation_id=t.conversation_id
                JOIN messages m ON m.tab_id=c.tab_id AND m.message_id=t.message_id AND m.sha256=t.answer_sha256
                LEFT JOIN messages u ON u.tab_id=m.tab_id AND u.ordinal=m.ordinal-1 AND u.role='user'
                WHERE t.status='DONE' AND t.action IN ('REVIEW_COMMAND','USER_INPUT_REQUIRED','NO_ACTION','WAIT_GITHUB_ACTIONS')
                  AND c.generating=0
                  AND m.role='assistant' AND m.complete=1 AND c.updated_at>=?
                  AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)""",
                (time.time() - STALE_SECONDS,)).fetchall()
            has_links = db.execute("SELECT 1 FROM sqlite_master WHERE name='task_github_runs'").fetchone()
            for task_id, action, answer, preceding in rows:
                if action == "WAIT_GITHUB_ACTIONS":
                    decision = completed_ci(answer, preceding or "")
                    if decision:
                        if not db.in_transaction:
                            db.execute("BEGIN IMMEDIATE")
                        approved = has_links and db.execute(
                            "SELECT 1 FROM task_github_runs WHERE task_id=? AND approved=1", (task_id,)).fetchone()
                        if not approved:
                            if has_links:
                                db.execute("DELETE FROM task_github_runs WHERE task_id=? AND approved=0", (task_id,))
                            self.write(db, task_id, "DONE", decision)
                    continue
                if decision := pending_ci(answer, result_request_only=action != "REVIEW_COMMAND"):
                    self.write(db, task_id, "DONE", decision)
            # Re-extraction can add a link to the same visible reply, which
            # creates a new digest without a new browser completion.
            rows = db.execute("""SELECT c.tab_id,c.conversation_id,m.message_id,m.sha256,m.text
                FROM chats c JOIN messages m USING(tab_id)
                WHERE c.generating=0 AND c.updated_at>=? AND m.role='assistant' AND m.complete=1
                  AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)
                  AND instr(m.text,'https://github.com/')>0
                  AND EXISTS (SELECT 1 FROM chat_tasks t
                    WHERE t.conversation_id=c.conversation_id AND t.message_id=m.message_id
                      AND t.answer_sha256<>m.sha256 AND t.status='DONE' AND t.action='WAIT_GITHUB_ACTIONS'
                      AND json_extract(t.analysis_details,'$.run_resolution')='pull_request'
                      AND json_extract(t.analysis_details,'$.github_pull_checks_url') IS NULL)
                  AND NOT EXISTS (SELECT 1 FROM chat_tasks t
                    WHERE t.conversation_id=c.conversation_id AND t.message_id=m.message_id
                      AND t.answer_sha256=m.sha256)
                  AND NOT EXISTS (SELECT 1 FROM chat_completion_inbox e
                    WHERE e.tab_id=c.tab_id AND e.conversation_id=c.conversation_id
                      AND e.message_id=m.message_id AND e.sha256=m.sha256)""",
                (time.time() - STALE_SECONDS,)).fetchall()
            for tab, conversation, message_id, sha256, answer in rows:
                decision = pending_ci(answer)
                if decision and decision.github_pull_checks_url:
                    message = dict(message_id=message_id, sha256=sha256, text=answer)
                    if self.insert(db, tab, conversation, message):
                        self.write(db, identity(conversation, message), "DONE", decision)


class ChatTaskEngine:
    def __init__(self, store, classifier: ChatTaskClassifier, *, auto_enabled: bool = True,
                 direct_task: Callable[[int, str, list[dict]], bool] | None = None,
                 direct_recovery: Callable[[], None] | None = None):
        self.store = store
        self.classifier = classifier
        self.ledger = TaskLedger(store)
        self.auto_enabled = auto_enabled
        self.direct_task = direct_task
        self.direct_recovery = direct_recovery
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
        messages = self.store.messages(tab_id, conversation_id=chat["conversation_id"], online=True)
        if (not messages or chat["generating"] or
                messages[-1]["role"] != "assistant" or not messages[-1]["complete"]):
            return None
        return chat, messages

    def enqueue(self, tab_id: int, *, manual: bool = False,
                conversation_id: str | None = None, message_key: tuple[str, str] | None = None,
                browser_completion: bool = False) -> bool:
        if conversation_id is None and message_key is None:
            latest = self.latest(tab_id)
            if not latest:
                return False
            chat, messages = latest
            conversation_id = chat["conversation_id"]
        else:
            if not conversation_id or not message_key:
                return False
            messages = self.store.messages(tab_id, conversation_id=conversation_id, online=True)
            for index, msg in enumerate(messages):
                if (msg["message_id"], msg["sha256"]) == message_key:
                    messages = messages[:index + 1]
                    break
            else:
                return False
        msg = messages[-1]
        if msg["role"] != "assistant" or not msg["complete"]:
            return False
        if browser_completion and not manual and self.direct_task and self.direct_task(tab_id, conversation_id, messages):
            return True
        task_id = identity(conversation_id, msg)
        if manual:
            queued = self.ledger.retry(tab_id, conversation_id, msg)
        else:
            queued = self.ledger.begin(tab_id, conversation_id, msg)
        if queued:
            self.jobs.put((tab_id, conversation_id, task_id, messages))
        return queued

    def tick(self):
        """GUI timer calls this; inference runs strictly on a different thread."""
        if not self.auto_enabled:
            return
        with self.store.lock:
            self.ledger.repair_current_ci_tasks()
            for event in self.store.completions():
                tab_id, conversation_id, message_id, sha256 = event
                if self.enqueue(tab_id, conversation_id=conversation_id, message_key=(message_id, sha256),
                                browser_completion=True):
                    self.store.outbox.observe_completion(event)
                self.store.acknowledge_completion(event)
            if self.direct_recovery:
                self.direct_recovery()

    def _still_current(self, tab_id: int, conversation_id: str, task_id: str) -> bool:
        messages = self.store.messages(tab_id, conversation_id=conversation_id, online=True)
        return any(msg["role"] == "assistant" and
                   identity(conversation_id, msg) == task_id for msg in messages)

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
