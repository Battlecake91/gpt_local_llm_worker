"""SQLite outbox for confirmed drafts and fixed replies authorized in the GUI."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, Field

from worker.chat_continuation import CONTINUATION_BLOCK, implementation_checkpoint
from worker.ollama_analysis import command_sources

MAX_DRAFT = 8000
FRESH_SECONDS = 90
SEND_SECONDS = 60
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}|"
    r"Bearer\s+\S+|(?:password|passwd|passwort|api[_-]?key|token|secret)\s*[:=]\s*\S+)",
    re.IGNORECASE,
)


class OutboxError(ValueError):
    pass


class DraftClaim(BaseModel):
    tab_id: int = Field(gt=0)
    conversation_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,256}$")
    document_nonce: str = Field(pattern=r"^[a-f0-9-]{36}$")
    text: str = Field(min_length=1, max_length=MAX_DRAFT)
    approved_reply: bool = False


class DraftReceipt(BaseModel):
    claim_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    status: Literal["SENT", "FAILED"]
    observed_message_id: str | None = Field(default=None, min_length=1, max_length=512)
    error: Literal[
        "", "tab_closed_or_changed", "document_changed", "generation_active",
        "origin_message_changed", "composer_unavailable", "composer_not_empty", "send_unavailable",
        "confirmation_missing", "delivery_uncertain",
    ] = ""


class ChatOutbox:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_outbound (
                job_id TEXT PRIMARY KEY, tab_id INTEGER NOT NULL, conversation_id TEXT NOT NULL,
                title TEXT NOT NULL, message_id TEXT NOT NULL, answer_sha256 TEXT NOT NULL,
                document_nonce TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL,
                claim_id TEXT, updated_at REAL NOT NULL, observed_message_id TEXT,
                error TEXT NOT NULL DEFAULT ''
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(chat_outbound)")}
            if "reply_key" not in columns:
                db.execute("ALTER TABLE chat_outbound ADD COLUMN reply_key TEXT")
                db.execute("ALTER TABLE chat_outbound ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS chat_reply_once
                ON chat_outbound(conversation_id,reply_key) WHERE reply_key IS NOT NULL""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_auto_reply (
                conversation_id TEXT PRIMARY KEY
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_auto_reply_turns (
                conversation_id TEXT NOT NULL, message_id TEXT NOT NULL, sha256 TEXT NOT NULL,
                tab_id INTEGER NOT NULL, nonce TEXT NOT NULL, observed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(conversation_id,message_id,sha256)
            )""")

    @contextmanager
    def transaction(self):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE chat_outbound SET status='FAILED', error='delivery_uncertain'
                          WHERE status='SENDING' AND updated_at<?""",
                       (time.time() - SEND_SECONDS,))
            db.execute("""UPDATE chat_outbound AS job
                          SET status='FAILED', error='document_changed'
                          WHERE status IN ('AWAITING_APPROVAL','READY') AND
                          (EXISTS (SELECT 1 FROM chats c LEFT JOIN chat_tab_documents d USING(tab_id)
                                   WHERE c.tab_id=job.tab_id
                                   AND (c.conversation_id<>job.conversation_id OR
                                        d.nonce IS NOT job.document_nonce))
                           OR EXISTS (SELECT 1 FROM messages m WHERE m.tab_id=job.tab_id
                                      AND m.message_id=job.message_id AND m.sha256<>job.answer_sha256))""")
            db.execute("""UPDATE chat_outbound SET status='FAILED', error='origin_message_changed'
                WHERE status='READY' AND (updated_at<? OR NOT EXISTS (
                    SELECT 1 FROM messages m WHERE m.tab_id=chat_outbound.tab_id
                      AND m.message_id=chat_outbound.message_id AND m.sha256=chat_outbound.answer_sha256
                      AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=m.tab_id)
                ))""", (time.time() - FRESH_SECONDS,))
            yield db

    @staticmethod
    def validate_text(text: str) -> str:
        text = text.replace("\r\n", "\n")
        if not text.strip() or len(text) > MAX_DRAFT or any(
            ord(ch) < 32 and ch not in "\n\t" for ch in text
        ):
            raise OutboxError("invalid_draft_text")
        if SECRET.search(text):
            raise OutboxError("possible_secret")
        return text

    @staticmethod
    def origin(db, tab_id, conversation_id, message_id, sha256):
        return db.execute("""SELECT c.title,d.nonce,c.generating
            FROM chats c JOIN messages m ON m.tab_id=c.tab_id
            JOIN chat_tab_documents d ON d.tab_id=c.tab_id
            WHERE c.tab_id=? AND c.conversation_id=? AND c.updated_at>=?
              AND m.message_id=? AND m.sha256=? AND m.complete=1""",
            (tab_id, conversation_id, time.time() - FRESH_SECONDS, message_id, sha256)
        ).fetchone()

    def create(self, tab_id, conversation_id, message_id, sha256, text) -> str:
        text = self.validate_text(text)
        # The current bridge token is also rejected by the GUI and claim API.
        with self.transaction() as db:
            origin = self.origin(db, tab_id, conversation_id, message_id, sha256)
            if not origin:
                raise OutboxError("origin_unavailable")
            title, nonce, _ = origin
            if db.execute("""SELECT 1 FROM chat_outbound WHERE tab_id=? AND conversation_id=?
                             AND status IN ('AWAITING_APPROVAL','READY','SENDING')""",
                          (tab_id, conversation_id)).fetchone():
                raise OutboxError("existing_draft")
            job_id = uuid.uuid4().hex
            db.execute("""INSERT INTO chat_outbound
                (job_id,tab_id,conversation_id,title,message_id,answer_sha256,document_nonce,text,status,updated_at)
                VALUES (?,?,?,?,?,?,?,?,'AWAITING_APPROVAL',?)""",
                (job_id, tab_id, conversation_id, title, message_id, sha256, nonce, text, time.time()))
            return job_id

    def auto_enabled(self, conversation_id: str) -> bool:
        with self.store.connect() as db:
            return db.execute("SELECT 1 FROM chat_auto_reply WHERE conversation_id=?",
                              (conversation_id,)).fetchone() is not None

    def set_auto(self, conversation_id: str, enabled: bool):
        with self.transaction() as db:
            if enabled:
                db.execute("INSERT OR IGNORE INTO chat_auto_reply VALUES (?)", (conversation_id,))
            else:
                db.execute("DELETE FROM chat_auto_reply WHERE conversation_id=?", (conversation_id,))
                db.execute("DELETE FROM chat_auto_reply_turns WHERE conversation_id=?", (conversation_id,))
                db.execute("""UPDATE chat_outbound SET status='CANCELLED',reply_key=NULL WHERE conversation_id=?
                    AND status='READY' AND automatic=1""", (conversation_id,))

    @staticmethod
    def capture_completion(db, event, nonce):
        tab_id, conversation_id, message_id, sha = event
        db.execute("""INSERT OR IGNORE INTO chat_auto_reply_turns
            (conversation_id,message_id,sha256,tab_id,nonce)
            SELECT conversation_id,?,?,?,? FROM chat_auto_reply WHERE conversation_id=?""",
            (message_id, sha, tab_id, nonce, conversation_id))

    def observe_completion(self, event):
        with self.store.connect() as db:
            db.execute("""UPDATE chat_auto_reply_turns SET observed=1
                WHERE tab_id=? AND conversation_id=? AND message_id=? AND sha256=?
                  AND nonce=(SELECT nonce FROM chat_tab_documents WHERE tab_id=chat_auto_reply_turns.tab_id)""",
                event)

    @staticmethod
    def latest_turn(db, tab_id, conversation_id):
        return db.execute("""SELECT c.title,d.nonce,a.message_id,a.sha256,a.text,u.text
            FROM chats c JOIN chat_tab_documents d USING(tab_id)
            JOIN messages a ON a.tab_id=c.tab_id
              AND a.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)
            JOIN messages u ON u.tab_id=c.tab_id AND u.ordinal=a.ordinal-1
            WHERE c.tab_id=? AND c.conversation_id=? AND c.updated_at>=? AND c.generating=0
              AND a.role='assistant' AND a.complete=1 AND u.role='user' AND u.complete=1""",
            (tab_id, conversation_id, time.time() - FRESH_SECONDS)).fetchone()

    @staticmethod
    def proposal(db, conversation_id, turn):
        _, _, message_id, sha, answer, preceding = turn
        task = db.execute("""SELECT task_id,action,analysis_details FROM chat_tasks
            WHERE conversation_id=? AND message_id=? AND answer_sha256=? AND status='DONE'
            ORDER BY rowid DESC LIMIT 1""", (conversation_id, message_id, sha)).fetchone()
        if task is None:
            return None
        task_id, action, details = task
        if action == "WAIT_GITHUB_ACTIONS":
            resolution = json.loads(details).get("run_resolution")
            if resolution == "pull_request":
                pull = db.execute("""SELECT url,head_sha,state FROM task_github_pull_results
                    WHERE task_id=? AND head_sha IS NOT NULL AND state IN ('success','failure')""",
                    (task_id,)).fetchone()
                if not pull:
                    return None
                url, head, state = pull
                return "ci-pr:" + url + "#" + head, {"success": "grün", "failure": "rot"}[state]
            run = db.execute("""SELECT l.url,r.conclusion,r.run_attempt FROM task_github_runs l
                JOIN watched_github_runs r USING(url)
                WHERE l.task_id=? AND l.conversation_id=? AND l.approved=1
                  AND r.status='completed' AND r.conclusion IN ('success','failure')""",
                (task_id, conversation_id)).fetchone()
            if run:
                key = "ci:" + run[0]
                if resolution == "direct_follow_up":
                    key += f"#request:{task_id}"
                elif run[2] > 1:
                    key += f"#{run[2]}"
                return key, {"success": "grün", "failure": "rot"}[run[1]]
        if action == "CONTINUE_REQUIRED":
            analysis = json.loads(details)
            if (not analysis.get("required_input") and not analysis.get("requires_user_approval")
                    and not analysis.get("commands")
                    and (implementation_checkpoint(answer, preceding)
                         or (not command_sources(answer) and not CONTINUATION_BLOCK.search(answer)))):
                return "continue:" + message_id, "Weiter"
        return None

    @staticmethod
    def available(db, conversation_id, reply_key, *, retry_unsent=False):
        return not db.execute("""SELECT 1 FROM chat_outbound WHERE conversation_id=? AND
            (status IN ('AWAITING_APPROVAL','READY','SENDING') OR
             (reply_key=? AND NOT (? AND status='FAILED' AND error='send_unavailable')))""",
            (conversation_id, reply_key, retry_unsent)).fetchone()

    def suggested_reply(self, tab_id, conversation_id, message_id, sha):
        with self.transaction() as db:
            turn = self.latest_turn(db, tab_id, conversation_id)
            if turn and turn[2:4] == (message_id, sha):
                proposal = self.proposal(db, conversation_id, turn)
                if proposal and self.available(db, conversation_id, proposal[0], retry_unsent=True):
                    return proposal[1]
        return None

    @staticmethod
    def insert_reply(db, tab_id, conversation_id, turn, proposal, *, automatic):
        title, nonce, message_id, sha, _, _ = turn
        key, text = proposal
        job_id = uuid.uuid4().hex
        db.execute("""INSERT INTO chat_outbound
            (job_id,tab_id,conversation_id,title,message_id,answer_sha256,document_nonce,text,
             status,updated_at,reply_key,automatic) VALUES (?,?,?,?,?,?,?,?,'READY',?,?,?)""",
            (job_id, tab_id, conversation_id, title, message_id, sha, nonce, text, time.time(), key, automatic))
        return job_id, nonce, text

    def send_suggestion(self, tab_id, conversation_id, message_id, sha, expected_text):
        with self.transaction() as db:
            turn = self.latest_turn(db, tab_id, conversation_id)
            if not turn or turn[2:4] != (message_id, sha):
                raise OutboxError("origin_unavailable")
            proposal = self.proposal(db, conversation_id, turn)
            if (not proposal or expected_text != proposal[1]
                    or not self.available(db, conversation_id, proposal[0], retry_unsent=True)):
                raise OutboxError("suggestion_not_current")
            db.execute("""UPDATE chat_outbound SET reply_key=NULL WHERE conversation_id=? AND reply_key=?
                AND status='FAILED' AND error='send_unavailable'""", (conversation_id, proposal[0]))
            self.insert_reply(db, tab_id, conversation_id, turn, proposal, automatic=False)

    def ready_reply(self, tab_id, conversation_id):
        with self.transaction() as db:
            turn = self.latest_turn(db, tab_id, conversation_id)
            if not turn:
                return None
            job = db.execute("""SELECT job_id,document_nonce,text FROM chat_outbound
                WHERE tab_id=? AND conversation_id=? AND status='READY'
                  AND document_nonce=? AND message_id=? AND answer_sha256=?""",
                (tab_id, conversation_id, *turn[1:4])).fetchone()
            previous = turn[-1].strip().casefold()
            if job is None and previous not in {"grün", "rot"} and db.execute(
                """SELECT 1 FROM chat_auto_reply_turns t
                    JOIN chat_auto_reply s USING(conversation_id)
                    WHERE t.tab_id=? AND t.conversation_id=? AND t.nonce=? AND t.message_id=? AND t.sha256=?
                      AND t.observed=1""",
                    (tab_id, conversation_id, *turn[1:4])).fetchone():
                proposal = self.proposal(db, conversation_id, turn)
                if (proposal and not (previous == "weiter" and proposal[1] == "Weiter")
                        and self.available(db, conversation_id, proposal[0])):
                    job = self.insert_reply(db, tab_id, conversation_id, turn, proposal, automatic=True)
            return dict(zip(("job_id", "document_nonce", "text"), job)) if job else None

    def pending(self, tab_id: int, conversation_id: str) -> dict | None:
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT job_id,title,message_id,text,document_nonce FROM chat_outbound
                WHERE tab_id=? AND conversation_id=? AND status='AWAITING_APPROVAL'""",
                (tab_id, conversation_id)).fetchone()
            return dict(row) if row else None

    def claim(self, job_id: str, claim: DraftClaim) -> dict:
        text = self.validate_text(claim.text)
        with self.transaction() as db:
            row = db.execute("""SELECT message_id,answer_sha256,text,reply_key FROM chat_outbound
                WHERE job_id=? AND tab_id=? AND conversation_id=? AND document_nonce=?
                AND status=?""",
                (job_id, claim.tab_id, claim.conversation_id, claim.document_nonce,
                 "READY" if claim.approved_reply else "AWAITING_APPROVAL")).fetchone()
            if not row:
                raise OutboxError("draft_not_current")
            origin = self.origin(db, claim.tab_id, claim.conversation_id, *row[:2])
            if not origin or origin[1] != claim.document_nonce:
                raise OutboxError("origin_unavailable")
            if origin[2]:
                raise OutboxError("generation_active")
            if claim.approved_reply:
                turn = self.latest_turn(db, claim.tab_id, claim.conversation_id)
                if (text != row[2] or not turn or turn[2:4] != row[:2]
                        or self.proposal(db, claim.conversation_id, turn) != (row[3], text)):
                    raise OutboxError("suggestion_not_current")
            claim_id = uuid.uuid4().hex
            db.execute("""UPDATE chat_outbound SET status='SENDING',text=?,claim_id=?,updated_at=?
                          WHERE job_id=?""", (text, claim_id, time.time(), job_id))
            result = {"claim_id": claim_id, "text": text, "message_id": row[0], "answer_sha256": row[1]}
            if claim.approved_reply:
                result["latest_only"] = True
            return result

    def finish(self, job_id: str, receipt: DraftReceipt) -> bool:
        if ((receipt.status == "SENT") != bool(receipt.observed_message_id) or
                (receipt.status == "FAILED") != bool(receipt.error)):
            return False
        with self.transaction() as db:
            return db.execute("""UPDATE chat_outbound SET status=?,error=?,
                observed_message_id=?,updated_at=? WHERE job_id=? AND claim_id=? AND status='SENDING'""",
                (receipt.status, receipt.error, receipt.observed_message_id, time.time(),
                 job_id, receipt.claim_id)).rowcount == 1

    def cancel(self, job_id: str) -> bool:
        with self.transaction() as db:
            return db.execute("""UPDATE chat_outbound SET status='CANCELLED',updated_at=?
                WHERE job_id=? AND status IN ('AWAITING_APPROVAL','READY')""",
                (time.time(), job_id)).rowcount == 1

    def latest(self, tab_id, conversation_id, message_id, sha256) -> dict | None:
        with self.transaction() as db:
            row = db.execute("""SELECT job_id,status,error,observed_message_id FROM chat_outbound
                WHERE conversation_id=? AND message_id=? AND answer_sha256=?
                  AND (tab_id=? OR status IN ('SENT','FAILED','CANCELLED'))
                ORDER BY rowid DESC LIMIT 1""", (conversation_id, message_id, sha256, tab_id)).fetchone()
        return dict(zip(("job_id", "status", "error", "observed_message_id"), row)) if row else None

    def fixed_reply_history(self, conversation_id: str | None = None) -> list[dict]:
        condition = "AND conversation_id=?" if conversation_id is not None else ""
        parameters = (conversation_id,) if conversation_id is not None else ()
        with self.transaction() as db:
            rows = db.execute(f"""SELECT title,conversation_id,message_id,answer_sha256,text,status,error,updated_at
                FROM chat_outbound WHERE (reply_key IS NOT NULL OR automatic=1) AND text IN ('grün','rot','Weiter')
                  {condition} ORDER BY updated_at DESC LIMIT 50""", parameters).fetchall()
        fields = ("title", "conversation_id", "message_id", "sha256", "text", "status", "error", "updated_at")
        return [dict(zip(fields, row)) for row in rows]
