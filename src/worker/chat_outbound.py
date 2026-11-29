"""SQLite outbox for drafts authored locally and explicitly confirmed in Brave."""
from __future__ import annotations

import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, Field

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
            db.execute("""CREATE TABLE IF NOT EXISTS chat_outbound (
                job_id TEXT PRIMARY KEY, tab_id INTEGER NOT NULL, conversation_id TEXT NOT NULL,
                title TEXT NOT NULL, message_id TEXT NOT NULL, answer_sha256 TEXT NOT NULL,
                document_nonce TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL,
                claim_id TEXT, updated_at REAL NOT NULL, observed_message_id TEXT,
                error TEXT NOT NULL DEFAULT ''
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
                          WHERE status='AWAITING_APPROVAL' AND
                          (EXISTS (SELECT 1 FROM chats c LEFT JOIN chat_tab_documents d USING(tab_id)
                                   WHERE c.tab_id=job.tab_id
                                   AND (c.conversation_id<>job.conversation_id OR
                                        d.nonce IS NOT job.document_nonce))
                           OR EXISTS (SELECT 1 FROM messages m WHERE m.tab_id=job.tab_id
                                      AND m.message_id=job.message_id AND m.sha256<>job.answer_sha256))""")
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
                             AND status IN ('AWAITING_APPROVAL','SENDING')""",
                          (tab_id, conversation_id)).fetchone():
                raise OutboxError("existing_draft")
            job_id = uuid.uuid4().hex
            db.execute("""INSERT INTO chat_outbound
                (job_id,tab_id,conversation_id,title,message_id,answer_sha256,document_nonce,text,status,updated_at)
                VALUES (?,?,?,?,?,?,?,?,'AWAITING_APPROVAL',?)""",
                (job_id, tab_id, conversation_id, title, message_id, sha256, nonce, text, time.time()))
            return job_id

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
            row = db.execute("""SELECT message_id,answer_sha256 FROM chat_outbound
                WHERE job_id=? AND tab_id=? AND conversation_id=? AND document_nonce=?
                AND status='AWAITING_APPROVAL'""",
                (job_id, claim.tab_id, claim.conversation_id, claim.document_nonce)).fetchone()
            if not row:
                raise OutboxError("draft_not_current")
            origin = self.origin(db, claim.tab_id, claim.conversation_id, *row)
            if not origin or origin[1] != claim.document_nonce:
                raise OutboxError("origin_unavailable")
            if origin[2]:
                raise OutboxError("generation_active")
            claim_id = uuid.uuid4().hex
            db.execute("""UPDATE chat_outbound SET status='SENDING',text=?,claim_id=?,updated_at=?
                          WHERE job_id=?""", (text, claim_id, time.time(), job_id))
            return {"claim_id": claim_id, "text": text, "message_id": row[0], "answer_sha256": row[1]}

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
                WHERE job_id=? AND status='AWAITING_APPROVAL'""",
                (time.time(), job_id)).rowcount == 1

    def latest(self, tab_id, conversation_id, message_id, sha256) -> dict | None:
        with self.transaction() as db:
            row = db.execute("""SELECT job_id,status,error,observed_message_id FROM chat_outbound
                WHERE conversation_id=? AND message_id=? AND answer_sha256=?
                  AND (tab_id=? OR status IN ('SENT','FAILED','CANCELLED'))
                ORDER BY rowid DESC LIMIT 1""", (conversation_id, message_id, sha256, tab_id)).fetchone()
        return dict(zip(("job_id", "status", "error", "observed_message_id"), row)) if row else None
