"""Bind chat tasks to exact GitHub Actions run URLs.

Explicit requests can enroll directly. Model proposals require per-run approval.
"""
from __future__ import annotations

import json
import re
import threading
import time

from worker.github_run_monitor import GitHubMonitorError, parse_run_url, extract_run_urls
from worker.chat_sync import STALE_SECONDS
from worker.chat_task_classifier import REPEAT, TaskDecision, canonical_pull_checks, pending_ci
from worker.chat_tasks import TaskLedger, identity
from worker.github_pull_checks import read_pull_checks

MONITOR = r"(?:überwach\w*|beobacht\w*|verfolg\w*|monitor\w*|watch|await)"
DIRECT_REQUEST = re.compile(
    rf"^(?:(?:bitte|please)\s+)?(?:"
    rf"(?:überwache?|beobachte?|verfolge?|monitor|monitore|watch|await|warte\s+auf|wait\s+for)\b|"
    r"(?:ich\s+)?bitte\s+um\s+(?:die\s+|das\s+)?(?:[üu]p?berwachung|ueberwachung|beobachtung|verfolgung|monitoring)\b|"
    rf"(?:(?:kannst|könntest|sollst|würdest)\s+du|(?:can|could|would)\s+you)\b.{{0,250}}\b{MONITOR}\b|"
    rf"(?:den|diesen|folgenden)\b.{{0,250}}\b{MONITOR}\b(?=\s*(?:[.!?:]|und\b|$))|"
    rf"beauftrage\s+den\s+worker\b.{{0,320}}\b(?:{MONITOR}|prüf\w*)\b|"
    rf"(?:gib|nenn\w*|such\w*|zeige?|give|find|show)\b.{{0,250}}\b"
    rf"(?:aufgabe|auftrag|task|request)\b.{{0,150}}\b{MONITOR}\b|"
    r"(?:prüf\w*|check)\b.{0,250}\b(?:meld\w*|benachrichtig\w*|notify|report)\b)",
    re.IGNORECASE,
)
CI_CONTEXT = re.compile(r"\b(?:ci|github|workflow|run|build|job)\b", re.IGNORECASE)
DELEGATED_REQUEST = re.compile(
    rf"^(?:bitte\s+)?(?:(?:kannst|könntest|würdest)\s+du\b|(?:erstelle|starte|erzeuge|lege|richte)\b)"
    rf".{{0,125}}\b(?:test|ci|workflow|run|build|job)\b.{{0,160}}"
    rf"\b(?:(?:mich|uns)\s+(?:darum\s+)?bitten?|(?:bitte|frage|fordere)\s+(?:mich|uns))"
    rf"\b.{{0,95}}\b{MONITOR}\b", re.IGNORECASE,
)
RERUN_REQUEST = re.compile(
    r"\b(?:(?:erneut|noch\s*mal|noch\s+einmal|neu)\s+(?:start\w*|gestart\w*|ausführ\w*|ausfuehr\w*)|"
    r"(?:re-?run|run\s+again))\b", re.IGNORECASE,
)
FOLLOW_UP_REQUEST = re.compile(
    r"bitte\s+(?:mich|uns)\s+(?:erneut|noch\s*mal|noch\s+einmal)\s+"
    r"um\s+(?:denselben|diesen|den|das)\s+(?:workflow|woprkflow|ci(?:[- ]run)?|run|job|test)[.!?]*",
    re.IGNORECASE,
)
MONITOR_INSTRUCTION = re.compile(
    r"^\s*(?:\*\*)?(?:bitte\s+)?(?:überwache|beobachte|verfolge)\s+", re.IGNORECASE | re.MULTILINE,
)
NON_REQUEST = re.compile(
    r"\b(?:nicht|kein(?:e[nmrs]?)?|ohne|never|without|do not|don['’]t|hypothetisch|hypothetical|"
    r"beispiel|example)\b", re.IGNORECASE,
)


def find_run_url(answer: str) -> tuple[str | None, str]:
    """Return exactly one unique valid run URL; never guess an ambiguous link."""
    urls = extract_run_urls(answer)
    if len(urls) == 1:
        return urls[0], "unique_assistant_run_link"
    return None, "ambiguous_run_links" if urls else "no_run_link_in_last_answer"


def requested_run_url(prompt: str, answer: str) -> str | None:
    """Match an explicit request and reject competing links in the paired turn."""
    if any(line.lstrip().startswith((">", "~~~", "\x60\x60\x60")) for line in prompt.splitlines()):
        return None
    user_urls = extract_run_urls(prompt)
    request = " ".join(prompt.split())
    if user_urls:
        # People often paste the link before the instruction. Replace only the
        # validated link, so a random leading URL cannot grant monitoring.
        for url in user_urls:
            if request.startswith(url) and request[len(url):].startswith((" ", "/ ")):
                request = request[len(url):].removeprefix("/").lstrip()
                break
    delegated = DELEGATED_REQUEST.match(request) and CI_CONTEXT.search(answer)
    if not (DIRECT_REQUEST.match(request) or delegated) or NON_REQUEST.search(request):
        return None
    if not user_urls and re.search(r"https?://", request, re.IGNORECASE):
        return None
    if not (user_urls or CI_CONTEXT.search(request) or delegated):
        return None
    urls = set(user_urls) | set(extract_run_urls(answer))
    return next(iter(urls)) if len(urls) == 1 else None


def repeated_run_url(messages: list[dict]) -> str | None:
    """Bind a short repeat to the immediately preceding CI request chain."""
    if len(messages) < 4:
        return None
    prompt, answer = messages[-2:]
    if not REPEAT.fullmatch(prompt["text"].strip()) or not MONITOR_INSTRUCTION.search(answer["text"]):
        return None
    url, _ = find_run_url(answer["text"])
    if not url:
        return None
    for end in range(len(messages) - 2, 1, -2):
        prior, reply = messages[end - 2:end]
        if (prior["role"] != "user" or reply["role"] != "assistant" or not prior["complete"]
                or not reply["complete"] or find_run_url(reply["text"])[0] != url
                or not MONITOR_INSTRUCTION.search(reply["text"])):
            return None
        if (requested_run_url(prior["text"], reply["text"]) == url
                or FOLLOW_UP_REQUEST.fullmatch(" ".join(prior["text"].split()))):
            return url
        if not REPEAT.fullmatch(prior["text"].strip()):
            return None
    return None


class TaskRunLinks:
    def __init__(self, store, monitor):
        self.store, self.monitor = store, monitor
        self.lock = threading.RLock()
        self.pull_progress = {}
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS task_github_runs (
                task_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                tab_id INTEGER NOT NULL, answer_sha256 TEXT NOT NULL,
                url TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, approved_at REAL
            )""")
            if "chat_title" not in {row[1] for row in db.execute("PRAGMA table_info(task_github_runs)")}:
                db.execute("ALTER TABLE task_github_runs ADD COLUMN chat_title TEXT NOT NULL DEFAULT ''")

    def pending_ci_requests(self, db):
        return db.execute("""SELECT t.task_id,c.tab_id,c.conversation_id,c.title,
                   m.message_id,m.sha256,m.text,d.nonce,
                   json_extract(t.analysis_details,'$.github_pull_checks_url'),t.github_run_url
            FROM chats c JOIN chat_tab_documents d USING(tab_id)
            JOIN chat_auto_reply s ON s.conversation_id=c.conversation_id
            JOIN messages m ON m.tab_id=c.tab_id
            JOIN chat_tasks t ON t.conversation_id=c.conversation_id
              AND t.message_id=m.message_id AND t.answer_sha256=m.sha256
            WHERE c.updated_at>=? AND c.generating=0 AND m.role='assistant' AND m.complete=1
              AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)
              AND t.status='DONE' AND t.action='WAIT_GITHUB_ACTIONS'
              AND ((json_extract(t.analysis_details,'$.run_resolution')='pull_request'
                    AND json_extract(t.analysis_details,'$.github_pull_checks_url') IS NOT NULL)
                OR (json_extract(t.analysis_details,'$.run_resolution')='unique' AND t.github_run_url IS NOT NULL))
              AND NOT EXISTS (SELECT 1 FROM task_github_runs l WHERE l.task_id=t.task_id AND l.approved=1)
              AND NOT EXISTS (SELECT 1 FROM task_github_pull_results r WHERE r.task_id=t.task_id
                AND r.state IN ('success','failure','unknown'))
            ORDER BY t.task_id""", (time.time() - STALE_SECONDS,)).fetchall()

    def pull_results(self, task_id=None):
        condition = "WHERE r.task_id=?" if task_id is not None else ""
        parameters = (time.time() - STALE_SECONDS, task_id) if task_id is not None else (time.time() - STALE_SECONDS,)
        with self.store.connect() as db:
            rows = db.execute(f"""SELECT r.task_id,r.url,r.head_sha,r.state,r.checks,t.chat_title,t.conversation_id,
                EXISTS (SELECT 1 FROM chats c JOIN chat_auto_reply a USING(conversation_id)
                    JOIN messages m USING(tab_id)
                    WHERE c.conversation_id=t.conversation_id AND c.generating=0 AND c.updated_at>=?
                      AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=c.tab_id)
                      AND m.message_id=t.message_id AND m.sha256=t.answer_sha256 AND m.complete=1)
                FROM task_github_pull_results r JOIN chat_tasks t USING(task_id)
                {condition} ORDER BY r.updated_at DESC LIMIT 100""", parameters).fetchall()
        return [{"task_id": r[0], "url": r[1], "head_sha": r[2],
                 "state": r[3] if r[7] or r[3] in {"success", "failure", "unknown"} else "paused",
                 "checks": json.loads(r[4]),
                 "chat_title": r[5], "conversation_id": r[6]} for r in rows]

    def pull_result(self, task_id):
        return next(iter(self.pull_results(task_id)), None) if task_id else None

    def poll_chat_ci(self):
        """Check current, source-backed CI requests in opted-in chats."""
        with self.store.connect() as db:
            rows = self.pending_ci_requests(db)
        with self.lock:
            active = {row[0] for row in rows}
            self.pull_progress = {key: value for key, value in self.pull_progress.items() if key in active}
            rows = [row for row in rows if self.pull_progress.get(row[0], 0) <= time.monotonic()]
        for row in rows:
            task_id, tab, conversation, title, _, sha, answer, _, checks, run = row
            decision = pending_ci(answer, result_request_only=True)
            if not decision or (decision.github_pull_checks_url, decision.github_run_url) != (checks, run):
                continue
            if checks and canonical_pull_checks(checks) != checks:
                continue
            result = read_pull_checks(checks) if checks else None
            if self.monitor.stop_event.is_set():
                return
            with self.store.lock, self.lock, self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if row not in self.pending_ci_requests(db):
                    return
                self.pull_progress[task_id] = time.monotonic() + self.monitor.interval
                if result:
                    db.execute("""INSERT INTO task_github_pull_results VALUES (?,?,?,?,?,?)
                        ON CONFLICT(task_id) DO UPDATE SET head_sha=excluded.head_sha,state=excluded.state,
                            checks=excluded.checks,updated_at=excluded.updated_at""",
                        (task_id, checks, result["head_sha"], result["state"],
                         json.dumps(result["checks"], ensure_ascii=False), time.time()))
                else:
                    self.monitor.enroll(db, run, refresh_completed=True, retry_error=True)
                    db.execute("""INSERT INTO task_github_runs
                        (task_id,conversation_id,tab_id,answer_sha256,url,approved,created_at,approved_at,chat_title)
                        VALUES (?,?,?,?,?,1,?,?,?)
                        ON CONFLICT(task_id) DO UPDATE SET url=excluded.url,approved=1,
                          approved_at=excluded.approved_at,tab_id=excluded.tab_id,chat_title=excluded.chat_title""",
                        (task_id, conversation, tab, sha, run, time.time(), time.time(), title))
            return

    def enroll_requested(self, tab_id: int, conversation_id: str, messages: list[dict],
                         *, recovery: bool = False) -> bool:
        """Enroll a new answer to the paired user's direct request, without inference."""
        if (len(messages) < 2 or messages[-2]["role"] != "user" or not messages[-2]["complete"]
                or messages[-1]["role"] != "assistant" or not messages[-1]["complete"]):
            return False
        prompt, answer = messages[-2:]
        url = requested_run_url(prompt["text"], answer["text"])
        follow_up = url is None and FOLLOW_UP_REQUEST.fullmatch(" ".join(prompt["text"].split())) is not None
        if follow_up and MONITOR_INSTRUCTION.search(answer["text"]):
            url, _ = find_run_url(answer["text"])
        if url is None:
            url = repeated_run_url(messages)
            follow_up = url is not None
        if not url:
            return False
        task_id = identity(conversation_id, answer)
        with self.store.lock, self.lock, self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            origin = db.execute("""SELECT c.title FROM chats c
                JOIN messages a ON a.tab_id=c.tab_id AND a.role='assistant' AND a.complete=1
                JOIN messages u ON u.tab_id=c.tab_id AND u.ordinal=a.ordinal-1 AND u.role='user'
                WHERE c.tab_id=? AND c.conversation_id=? AND c.updated_at>=?
                  AND a.message_id=? AND a.sha256=? AND a.text=? AND u.message_id=? AND u.sha256=?
                  AND u.text=? AND u.complete=1""",
                (tab_id, conversation_id, time.time() - STALE_SECONDS, answer["message_id"],
                 answer["sha256"], answer["text"], prompt["message_id"], prompt["sha256"],
                 prompt["text"])).fetchone()
            if origin is None:
                return False
            if follow_up:
                previous = db.execute("""SELECT url FROM task_github_runs
                    WHERE conversation_id=? AND approved=1
                    ORDER BY approved_at DESC,rowid DESC LIMIT 1""", (conversation_id,)).fetchone()
                if previous is None or previous[0] != url:
                    return False
            if recovery:
                pending = db.execute("""SELECT 1 FROM chat_tasks t
                    JOIN chat_auto_reply_turns e ON e.conversation_id=t.conversation_id
                      AND e.message_id=t.message_id AND e.sha256=t.answer_sha256
                    JOIN chat_auto_reply s ON s.conversation_id=e.conversation_id
                    JOIN chat_tab_documents d ON d.tab_id=e.tab_id AND d.nonce=e.nonce
                    JOIN chats c ON c.tab_id=e.tab_id AND c.conversation_id=e.conversation_id
                    LEFT JOIN task_github_runs l USING(task_id)
                    WHERE t.task_id=? AND t.status='DONE' AND t.action='WAIT_GITHUB_ACTIONS'
                      AND e.tab_id=? AND e.observed=1 AND c.generating=0
                      AND e.message_id=(SELECT message_id FROM messages
                        WHERE tab_id=e.tab_id ORDER BY ordinal DESC LIMIT 1)
                      AND (t.github_run_url IS NULL OR t.github_run_url=?)
                      AND (l.task_id IS NULL OR (l.approved=0 AND l.url=?))""",
                    (task_id, tab_id, url, url)).fetchone()
                if not pending:
                    return False
            elif not TaskLedger.insert(db, tab_id, conversation_id, answer):
                return False
            self.monitor.enroll(db, url, retry_error=True, refresh_completed=True,
                                rerun=bool(RERUN_REQUEST.search(prompt["text"])))
            db.execute("""INSERT INTO task_github_runs
                (task_id,conversation_id,tab_id,answer_sha256,url,approved,created_at,approved_at,chat_title)
                VALUES (?,?,?,?,?,1,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET approved=1,approved_at=excluded.approved_at,
                    tab_id=excluded.tab_id,chat_title=excluded.chat_title""",
                (task_id, conversation_id, tab_id, answer["sha256"], url, time.time(), time.time(), origin[0]))
            TaskLedger.write(db, task_id, "DONE", TaskDecision(
                "WAIT_GITHUB_ACTIONS", "GitHub-Run überwachen",
                "Dein Überwachungsauftrag benennt einen eindeutig zugeordneten GitHub-Actions-Run.",
                "", False, github_run_url=url,
                run_resolution="direct_follow_up" if follow_up else "direct_request",
            ))
        self.monitor.wakeup.set()
        return True

    def recover_current(self):
        """Recheck a pending task only if it is still the observed live reply."""
        with self.store.lock:
            with self.store.connect() as db:
                rows = db.execute("""SELECT c.tab_id,c.conversation_id,e.message_id,e.sha256
                    FROM chat_auto_reply_turns e JOIN chat_auto_reply s USING(conversation_id)
                    JOIN chats c ON c.tab_id=e.tab_id AND c.conversation_id=e.conversation_id
                    JOIN chat_tab_documents d ON d.tab_id=e.tab_id AND d.nonce=e.nonce
                    JOIN messages m ON m.tab_id=e.tab_id AND m.message_id=e.message_id AND m.sha256=e.sha256
                    JOIN chat_tasks t ON t.conversation_id=e.conversation_id
                      AND t.message_id=e.message_id AND t.answer_sha256=e.sha256
                    LEFT JOIN task_github_runs l USING(task_id)
                    WHERE e.observed=1 AND c.updated_at>=? AND c.generating=0
                      AND m.role='assistant' AND m.complete=1
                      AND m.ordinal=(SELECT max(ordinal) FROM messages WHERE tab_id=e.tab_id)
                      AND t.status='DONE' AND t.action='WAIT_GITHUB_ACTIONS' AND COALESCE(l.approved,0)=0""",
                    (time.time() - STALE_SECONDS,)).fetchall()
            for tab_id, conversation_id, message_id, sha in rows:
                messages = self.store.messages(tab_id, conversation_id=conversation_id, online=True)
                if messages and (messages[-1]["message_id"], messages[-1]["sha256"]) == (message_id, sha):
                    self.enroll_requested(tab_id, conversation_id, messages, recovery=True)

    def propose(self, task: dict, chat: dict, messages: list[dict]) -> bool:
        if (task["action"] != "WAIT_GITHUB_ACTIONS" or task["status"] != "DONE"
                or not chat["online"] or chat["generating"]
                or chat["conversation_id"] != task["conversation_id"]
                or not messages or messages[-1]["role"] != "assistant"
                or not messages[-1]["complete"]
                or identity(chat["conversation_id"], messages[-1]) != task["task_id"]):
            return False
        # The model may select a link from earlier assistant replies. Validate
        # the exact string against captured assistant turns, never LLM prose.
        candidates = {candidate for message in messages
                      if message["role"] == "assistant"
                      for candidate in extract_run_urls(message["text"])}
        model_url = task.get("github_run_url")
        if model_url is not None:
            if model_url not in candidates:
                return False
            url = model_url
        else:
            if task.get("run_resolution") is not None:
                return False
            url, _ = find_run_url(messages[-1]["text"])
            if not url:
                return False
        with self.lock, self.store.connect() as db:
            existing = db.execute("SELECT url,approved,tab_id FROM task_github_runs WHERE task_id=?",
                                  (task["task_id"],)).fetchone()
            if existing and existing[1]:
                return existing[0] == url
            if existing and existing[0] == url and existing[2] == chat["tab_id"]:
                return True
            db.execute("""INSERT INTO task_github_runs
                (task_id,conversation_id,tab_id,answer_sha256,url,created_at,chat_title)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET
                url=excluded.url,tab_id=excluded.tab_id,chat_title=excluded.chat_title
                WHERE approved=0""", (task["task_id"], task["conversation_id"],
                    chat["tab_id"], messages[-1]["sha256"], url, time.time(), chat.get("title", "")))
        return True

    def get(self, task_id: str) -> dict | None:
        with self.lock, self.store.connect() as db:
            row = db.execute("""SELECT task_id,conversation_id,tab_id,
                answer_sha256,url,approved FROM task_github_runs
                WHERE task_id=?""", (task_id,)).fetchone()
        if row is None:
            return None
        return {"task_id":row[0], "conversation_id":row[1], "tab_id":row[2],
                "answer_sha256":row[3], "url":row[4], "approved":bool(row[5])}

    def approve(self, task_id: str, *, expected_url: str, tab_id: int | None = None) -> str:
        """Require live, matching chat and exact displayed URL at approval time."""
        with self.store.lock, self.lock, self.store.connect() as db:
            link = self.get(task_id)
            if link is None or link["url"] != expected_url:
                raise GitHubMonitorError("proposal_missing_or_changed")
            tab_id = tab_id if tab_id is not None else link["tab_id"]
            chat = next((c for c in self.store.list()
                         if c["tab_id"] == tab_id and c["online"]
                         and c["conversation_id"] == link["conversation_id"]
                         and not c["generating"]), None)
            if chat is None:
                raise GitHubMonitorError("origin_chat_not_active")
            messages = self.store.messages(tab_id, conversation_id=link["conversation_id"], online=True)
            context = []
            for message in messages:
                context.append(message)
                if (message["role"] == "assistant" and message["complete"] and
                        identity(link["conversation_id"], message) == task_id):
                    break
            else:
                raise GitHubMonitorError("origin_answer_changed")
            if expected_url not in {url for message in context if message["role"] == "assistant"
                                    for url in extract_run_urls(message["text"])}:
                raise GitHubMonitorError("origin_answer_changed")
            db.execute("BEGIN IMMEDIATE")
            task = db.execute("SELECT status,action,github_run_url,analysis_details FROM chat_tasks WHERE task_id=?",
                              (task_id,)).fetchone()
            if not task or task[:2] != ("DONE", "WAIT_GITHUB_ACTIONS"):
                raise GitHubMonitorError("task_not_awaiting_github")
            if task[2] != expected_url and (task[2] is not None or json.loads(task[3]).get("run_resolution")):
                raise GitHubMonitorError("proposal_missing_or_changed")
            result = parse_run_url(expected_url).url
            if link["approved"]:
                return result
            rerun = len(context) >= 2 and context[-2]["role"] == "user" and RERUN_REQUEST.search(context[-2]["text"])
            self.monitor.enroll(db, result, restart_inactive=True, refresh_completed=True, rerun=bool(rerun))
            db.execute("""UPDATE task_github_runs SET approved=1,
                approved_at=?,tab_id=?,chat_title=? WHERE task_id=? AND approved=0""",
                (time.time(), tab_id, chat["title"], task_id))
        self.monitor.wakeup.set()
        return result

    def origins(self, url: str) -> list[str]:
        with self.store.connect() as db:
            rows = db.execute("""SELECT link.chat_title,link.conversation_id,task.message_id
                FROM task_github_runs link LEFT JOIN chat_tasks task USING(task_id)
                WHERE link.url=? AND link.approved=1 ORDER BY link.approved_at""", (url,)).fetchall()
        return [f"{title or conversation} ({conversation}) · Nachricht {message or 'unbekannt'}"
                for title, conversation, message in rows]

    def latest_approved_for_conversation(self, conversation_id: str) -> dict | None:
        """Latest user-approved GitHub run for the selected conversation only."""
        with self.lock, self.store.connect() as db:
            row = db.execute("""SELECT task_id FROM task_github_runs
                WHERE conversation_id=? AND approved=1
                ORDER BY approved_at DESC LIMIT 1""", (conversation_id,)).fetchone()
        return self.status(row[0]) if row else None

    def status(self, task_id: str) -> dict | None:
        link = self.get(task_id)
        if link is None:
            return None
        run = next(iter(self.monitor.list(link["url"])), None)
        return {**link, "run": run}
