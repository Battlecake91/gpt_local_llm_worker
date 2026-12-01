"""Loopback snapshot intake and manual draft transport for opted-in ChatGPT tabs."""
from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from worker.chat_outbound import ChatOutbox, DraftClaim, DraftReceipt, OutboxError

MAX_MESSAGES = 500
MAX_TEXT = 256_000
MAX_TOTAL = 2_000_000
STALE_SECONDS = 90
STABLE_REPLY_SECONDS = 2.0
Turn = tuple[str, str, str]


@dataclass(frozen=True)
class CaptureBaseline:
    route: tuple[str, str]
    tail: tuple[Turn, ...]
    since: float


class ChatMessage(BaseModel):
    role: str
    message_id: str = Field(min_length=1, max_length=512)
    text: str = Field(max_length=MAX_TEXT)
    complete: bool = False


class ChatSnapshot(BaseModel):
    tab_id: int = Field(gt=0)
    conversation_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,256}$")
    title: str = Field(max_length=200)
    generating: bool
    messages: list[ChatMessage] = Field(max_length=MAX_MESSAGES)
    completed_message_id: str | None = Field(default=None, max_length=512)
    document_nonce: str | None = Field(default=None, pattern=r"^[a-f0-9-]{36}$")
    observed_prompt_id: str | None = Field(default=None, min_length=1, max_length=512)
    capture_state: Literal["tracking", "cancelled"] | None = None


class ChatStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.observed_replies: dict[int, tuple[tuple, float, bool]] = {}
        self.capture_baselines: dict[int, CaptureBaseline] = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS chats (
                tab_id INTEGER PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                title TEXT NOT NULL,
                generating INTEGER NOT NULL,
                updated_at REAL NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                tab_id INTEGER NOT NULL,
                ordinal INTEGER NOT NULL,
                message_id TEXT NOT NULL,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                complete INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                PRIMARY KEY(tab_id, ordinal)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_completion_inbox (
                tab_id INTEGER NOT NULL, conversation_id TEXT NOT NULL,
                message_id TEXT NOT NULL, sha256 TEXT NOT NULL, received_at REAL NOT NULL,
                PRIMARY KEY(tab_id, conversation_id, message_id, sha256)
            )""")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_completions'").fetchone():
                db.execute("""INSERT OR IGNORE INTO chat_completion_inbox
                    SELECT tab_id,conversation_id,message_id,sha256,? FROM chat_completions""", (time.time(),))
                db.execute("DELETE FROM chat_completions")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_tab_documents (
                tab_id INTEGER PRIMARY KEY, nonce TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS task_github_pull_results (
                task_id TEXT PRIMARY KEY, url TEXT NOT NULL, head_sha TEXT,
                state TEXT NOT NULL, checks TEXT NOT NULL, updated_at REAL NOT NULL
            )""")
        self.outbox = ChatOutbox(self)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            yield db

    def put(self, snapshot: ChatSnapshot):
        if sum(len(m.text) for m in snapshot.messages) > MAX_TOTAL:
            raise ValueError("snapshot_too_large")
        if any(m.role not in ("user", "assistant") for m in snapshot.messages):
            raise ValueError("invalid_role")
        ids = [m.message_id for m in snapshot.messages]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_message_id")
        completion = snapshot.messages[-1] if snapshot.messages else None
        if snapshot.completed_message_id is not None and (
            snapshot.generating or snapshot.capture_state == "cancelled" or completion is None or
            completion.message_id != snapshot.completed_message_id or
            completion.role != "assistant" or not completion.complete or not completion.text.strip()
        ):
            raise ValueError("invalid_completion")
        prompt = next((message for message in reversed(snapshot.messages[:-1])
                       if message.role == "user"), None)
        if snapshot.observed_prompt_id is not None and (
            not snapshot.document_nonce or snapshot.generating or snapshot.completed_message_id is not None or
            completion is None or completion.role != "assistant" or not completion.complete or
            not completion.text.strip() or prompt is None or not prompt.complete or
            prompt.message_id != snapshot.observed_prompt_id
        ):
            raise ValueError("invalid_observed_reply")
        rows = [
            (snapshot.tab_id, i, m.message_id, m.role, m.text,
             int(m.complete), hashlib.sha256(m.text.encode("utf-8")).hexdigest())
            for i, m in enumerate(snapshot.messages)
        ]
        with self.lock:
            baseline, continuation = self.observe_continuation(snapshot, rows)
            prompt_id = snapshot.observed_prompt_id or continuation
            candidate, stabilized = self.observe_reply(snapshot, rows, prompt_id)
            with self.connect() as db:
                db.execute("""INSERT INTO chats VALUES (?,?,?,?,?)
                    ON CONFLICT(tab_id) DO UPDATE SET
                    conversation_id=excluded.conversation_id,
                    title=excluded.title,
                    generating=excluded.generating,
                    updated_at=excluded.updated_at""",
                    (snapshot.tab_id, snapshot.conversation_id,
                     snapshot.title, int(snapshot.generating), time.time()))
                if snapshot.document_nonce is not None:
                    db.execute("""INSERT INTO chat_tab_documents VALUES (?,?)
                        ON CONFLICT(tab_id) DO UPDATE SET nonce=excluded.nonce""",
                        (snapshot.tab_id, snapshot.document_nonce))
                else:
                    db.execute("DELETE FROM chat_tab_documents WHERE tab_id=?", (snapshot.tab_id,))
                db.execute("DELETE FROM messages WHERE tab_id=?", (snapshot.tab_id,))
                db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", rows)
                tail = rows[-1] if rows else None
                db.execute("""DELETE FROM chat_auto_reply_turns WHERE tab_id=? AND
                    (conversation_id<>? OR nonce IS NOT ? OR message_id IS NOT ? OR sha256 IS NOT ?)""",
                    (snapshot.tab_id, snapshot.conversation_id, snapshot.document_nonce,
                     tail[2] if tail else None, tail[-1] if tail else None))
                message_id = snapshot.completed_message_id or (rows[-1][2] if stabilized else None)
                if message_id is not None:
                    event = (snapshot.tab_id, snapshot.conversation_id, message_id, rows[-1][-1])
                    inserted = db.execute("INSERT OR IGNORE INTO chat_completion_inbox VALUES (?,?,?,?,?)",
                                          (*event, time.time())).rowcount
                    if inserted and snapshot.document_nonce:
                        self.outbox.capture_completion(db, event, snapshot.document_nonce)
            if candidate is not None:
                self.observed_replies[snapshot.tab_id] = candidate
            else:
                self.observed_replies.pop(snapshot.tab_id, None)
            if baseline is None:
                self.capture_baselines.pop(snapshot.tab_id, None)
            else:
                if stabilized and continuation:
                    baseline = CaptureBaseline(baseline.route, self.turns(rows)[-2:], monotonic())
                self.capture_baselines[snapshot.tab_id] = baseline

    @staticmethod
    def turns(rows: list[tuple]) -> tuple[Turn, ...]:
        return tuple((row[3], row[2], row[-1]) for row in rows)

    def observe_continuation(self, snapshot: ChatSnapshot, rows: list[tuple]):
        """Use only an append to a previously observed tail in the same document."""
        if snapshot.capture_state is None or snapshot.document_nonce is None:
            return None, None
        route = (snapshot.conversation_id, snapshot.document_nonce)
        previous = self.capture_baselines.get(snapshot.tab_id)
        if previous and previous.route != route:
            previous = None
        turns = self.turns(rows)
        if not turns or snapshot.generating or turns[-1][0] != "assistant":
            return previous, None
        now = monotonic()
        tail = turns[-2:]
        stable = (len(tail) == 2 and tail[0][0] == "user" and bool(rows[-1][5]) and
                  not any(re.fullmatch(r"(?:user|assistant):[0-9]+", turn[1]) for turn in tail))
        current = CaptureBaseline(route, tail, now)
        if snapshot.capture_state == "cancelled":
            return (current if len(tail) == 2 and tail[0][0] == "user" else previous), None
        if not stable:
            return previous, None
        if previous is None or snapshot.completed_message_id is not None:
            return current, None
        if previous.tail == tail:
            return previous, None
        if turns[-4:-2] == previous.tail:
            if now - previous.since >= STABLE_REPLY_SECONDS:
                return previous, tail[0][1]
            return previous, None
        # Missing or edited ancestry starts a new baseline without a capture.
        return current, None

    def observe_reply(self, snapshot: ChatSnapshot, rows: list[tuple], prompt_id: str | None):
        """Confirm a browser-attested fresh reply over independent snapshots."""
        if prompt_id is None or snapshot.capture_state == "cancelled":
            return None, False
        prompt = next(row for row in rows if row[2] == prompt_id)
        key = (snapshot.conversation_id, snapshot.document_nonce, prompt[2], prompt[-1],
               rows[-1][2], rows[-1][-1])
        previous = self.observed_replies.get(snapshot.tab_id)
        now = monotonic()
        if previous is None or previous[0] != key:
            return (key, now, False), False
        _, since, admitted = previous
        stabilized = not admitted and now - since >= STABLE_REPLY_SECONDS
        return (key, since, admitted or stabilized), stabilized

    def completions(self):
        with self.connect() as db:
            cutoff = time.time() - STALE_SECONDS
            db.execute("DELETE FROM chat_completion_inbox WHERE received_at<?", (cutoff,))
            return db.execute("""SELECT event.tab_id,event.conversation_id,event.message_id,event.sha256
                FROM chat_completion_inbox event
                JOIN chats c ON c.tab_id=event.tab_id AND c.conversation_id=event.conversation_id
                JOIN messages m ON m.tab_id=event.tab_id AND m.message_id=event.message_id
                  AND m.sha256=event.sha256
                WHERE m.role='assistant' AND m.complete=1 AND c.updated_at>=?
                ORDER BY event.rowid LIMIT 100""", (cutoff,)).fetchall()

    def acknowledge_completion(self, event):
        with self.connect() as db:
            db.execute("""DELETE FROM chat_completion_inbox WHERE tab_id=? AND conversation_id=?
                       AND message_id=? AND sha256=?""", event)

    def remove(self, tab_id: int, conversation_id: str | None = None):
        with self.lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if conversation_id is not None and not db.execute(
                    "SELECT 1 FROM chats WHERE tab_id=? AND conversation_id=?",
                    (tab_id, conversation_id)).fetchone():
                return
            self.remove_tab(db, tab_id)

    def remove_tab(self, db, tab_id: int):
        self.observed_replies.pop(tab_id, None)
        self.capture_baselines.pop(tab_id, None)
        db.execute("""UPDATE chat_outbound SET status='FAILED', error='tab_closed_or_changed'
                    WHERE tab_id=? AND status IN ('AWAITING_APPROVAL','READY')""", (tab_id,))
        db.execute("DELETE FROM chat_tab_documents WHERE tab_id=?", (tab_id,))
        db.execute("DELETE FROM chat_completion_inbox WHERE tab_id=?", (tab_id,))
        db.execute("DELETE FROM chat_auto_reply_turns WHERE tab_id=?", (tab_id,))
        db.execute("DELETE FROM messages WHERE tab_id=?", (tab_id,))
        db.execute("DELETE FROM chats WHERE tab_id=?", (tab_id,))

    def list(self):
        now = time.time()
        with self.lock, self.connect() as db:
            # Expired tabs are not monitored. Remove abandoned snapshots even
            # when the browser was killed before it could send DELETE.
            old = [row[0] for row in db.execute(
                "SELECT tab_id FROM chats WHERE updated_at < ?", (now - 240,))]
            for tab_id in old:
                self.remove_tab(db, tab_id)
            rows = db.execute(
                "SELECT tab_id,conversation_id,title,generating,updated_at "
                "FROM chats ORDER BY updated_at DESC").fetchall()
            return [{"tab_id": r[0], "conversation_id": r[1],
                     "title": r[2], "generating": bool(r[3]),
                     "online": now - r[4] <= STALE_SECONDS,
                     "last_seen_seconds": round(max(0, now-r[4]), 1)}
                    for r in rows]

    def messages(self, tab_id: int, *, conversation_id: str | None = None,
                 online: bool = False):
        with self.lock, self.connect() as db:
            db.execute("BEGIN")
            if conversation_id is not None:
                chat = db.execute("SELECT conversation_id,updated_at FROM chats WHERE tab_id=?",
                                  (tab_id,)).fetchone()
                if (not chat or chat[0] != conversation_id or
                        (online and time.time() - chat[1] > STALE_SECONDS)):
                    return []
            rows = db.execute(
                "SELECT ordinal,message_id,role,text,complete,sha256 "
                "FROM messages WHERE tab_id=? ORDER BY ordinal", (tab_id,)).fetchall()
        return [{"ordinal": r[0], "message_id": r[1], "role": r[2],
                 "text": r[3], "complete": bool(r[4]), "sha256": r[5]}
                for r in rows]


def create_app(store: ChatStore, token: str, extension_id: str, *,
               workbench_port: int | None = None) -> FastAPI:
    if len(token) < 32:
        raise ValueError("weak_token")
    if not re.fullmatch(r"[a-p]{32}", extension_id):
        raise ValueError("invalid_extension_id")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    origin = "chrome-extension://" + extension_id

    @app.middleware("http")
    async def require_browser_origin(request, call_next):
        # Privileged extension fetches may omit Origin. Those requests must
        # still present the strong bearer token at the endpoint.
        # A supplied Origin is always checked against the configured extension.
        supplied_origin = request.headers.get("origin")
        path = request.url.path
        if workbench_port is not None and (path == "/workbench" or path.startswith("/workbench/")):
            host = f"127.0.0.1:{workbench_port}"
            if (request.headers.get("host") != host
                    or supplied_origin not in {None, "http://" + host}
                    or request.headers.get("sec-fetch-site") not in {None, "none", "same-origin"}):
                return JSONResponse({"detail": "invalid_workbench_origin"}, status_code=403)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
            )
            return response
        if supplied_origin is not None and supplied_origin != origin:
            return JSONResponse({"detail": "invalid_origin"}, status_code=403)
        return await call_next(request)

    def authenticate(authorization: str | None):
        if not authorization or not hmac.compare_digest(authorization, "Bearer " + token):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.post("/v2/snapshot")
    def snapshot(body: ChatSnapshot, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            store.put(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True}

    @app.delete("/v2/tabs/{tab_id}")
    def remove(tab_id: int, conversation_id: str | None = None,
               authorization: str | None = Header(default=None)):
        authenticate(authorization)
        store.remove(tab_id, conversation_id)
        return {"ok": True}

    @app.get("/v2/health")
    def health(authorization: str | None = Header(default=None)):
        authenticate(authorization)
        return {"ok": True, "extension_id": extension_id}

    @app.get("/v2/outbound/{tab_id}/{conversation_id}")
    def outbound(tab_id: int, conversation_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        return {"draft": store.outbox.pending(tab_id, conversation_id)}

    @app.post("/v2/outbound/{tab_id}/{conversation_id}/ready")
    def ready_reply(tab_id: int, conversation_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        return {"reply": store.outbox.ready_reply(tab_id, conversation_id)}

    @app.post("/v2/outbound/{job_id}/claim")
    def claim(job_id: str, body: DraftClaim, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            if token in body.text:
                raise OutboxError("possible_secret")
            return store.outbox.claim(job_id, body)
        except OutboxError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/v2/outbound/{job_id}/receipt")
    def receipt(job_id: str, body: DraftReceipt, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        if not store.outbox.finish(job_id, body):
            raise HTTPException(status_code=409, detail="receipt_not_current")
        return {"ok": True}

    @app.post("/v2/outbound/{job_id}/cancel")
    def cancel(job_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        if not store.outbox.cancel(job_id):
            raise HTTPException(status_code=409, detail="draft_not_current")
        return {"ok": True}

    # Explicit extension authorization header triggers a CORS preflight.
    # Wrap the origin-checking middleware so OPTIONS can be answered safely.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )
    return app
