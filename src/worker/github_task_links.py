"""Bind a GitHub Actions run URL to an Ollama WAIT_GITHUB_ACTIONS task.

Only exact links in the completed assistant answer qualify. The user must
approve the proposed link explicitly before any network polling starts.
"""
from __future__ import annotations

import re
import threading
import time

from worker.github_run_monitor import GitHubMonitorError, parse_run_url, extract_run_urls
from worker.chat_tasks import identity


LINK = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[1-9][0-9]{0,18}/?")


def find_run_url(answer: str) -> tuple[str | None, str]:
    """Return exactly one unique valid run URL; never guess an ambiguous link."""
    urls = set()
    for match in LINK.finditer(answer):
        before = answer[match.start()-1:match.start()] if match.start() else ""
        after = answer[match.end():match.end()+1]
        if before and (before.isalnum() or before in "/@._-"):
            continue
        if after and (after.isalnum() or after in "/?&#"):
            continue
        try:
            urls.add(parse_run_url(match.group()).url)
        except GitHubMonitorError:
            continue
    if len(urls) == 1:
        return next(iter(urls)), "unique_assistant_run_link"
    return None, "ambiguous_run_links" if urls else "no_run_link_in_last_answer"


class TaskRunLinks:
    def __init__(self, store, monitor):
        self.store, self.monitor = store, monitor
        self.lock = threading.RLock()
        with store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS task_github_runs (
                task_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                tab_id INTEGER NOT NULL, answer_sha256 TEXT NOT NULL,
                url TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, approved_at REAL
            )""")

    def propose(self, task: dict, chat: dict, messages: list[dict]) -> bool:
        if (task["action"] != "WAIT_GITHUB_ACTIONS" or task["status"] != "DONE"
                or not chat["online"] or chat["generating"]
                or chat["tab_id"] != task["tab_id"]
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
            url, _ = find_run_url(messages[-1]["text"])
            if not url:
                return False
        with self.lock, self.store.connect() as db:
            existing = db.execute("SELECT url FROM task_github_runs WHERE task_id=?",
                                  (task["task_id"],)).fetchone()
            if existing:
                return existing[0] == url
            db.execute("""INSERT INTO task_github_runs
                (task_id,conversation_id,tab_id,answer_sha256,url,created_at)
                VALUES (?,?,?,?,?,?)""", (task["task_id"], task["conversation_id"],
                    task["tab_id"], messages[-1]["sha256"], url, time.time()))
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

    def approve(self, task_id: str, *, expected_url: str) -> str:
        """Require live, matching chat and exact displayed URL at approval time."""
        link = self.get(task_id)
        if link is None or link["url"] != expected_url:
            raise GitHubMonitorError("proposal_missing_or_changed")
        chat = next((c for c in self.store.list()
                     if c["tab_id"] == link["tab_id"] and c["online"]
                     and c["conversation_id"] == link["conversation_id"]
                     and not c["generating"]), None)
        if chat is None:
            raise GitHubMonitorError("origin_chat_not_active")
        messages = self.store.messages(link["tab_id"])
        if (not messages or not messages[-1]["complete"]
                or messages[-1]["role"] != "assistant"
                or identity(link["conversation_id"], messages[-1]) != task_id
                or messages[-1]["sha256"] != link["answer_sha256"]
                or link["url"] not in {
                    url for message in messages if message["role"] == "assistant"
                    for url in extract_run_urls(message["text"])
                }):
            raise GitHubMonitorError("origin_answer_changed")
        with self.lock, self.store.connect() as db:
            task = db.execute("SELECT status,action FROM chat_tasks WHERE task_id=?",
                              (task_id,)).fetchone()
            if not task or task != ("DONE", "WAIT_GITHUB_ACTIONS"):
                raise GitHubMonitorError("task_not_awaiting_github")
            # The monitor is authorized only through this explicit GUI action.
            result = self.monitor.watch(expected_url)
            db.execute("""UPDATE task_github_runs SET approved=1,
                approved_at=? WHERE task_id=?""", (time.time(), task_id))
        return result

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
        run = next((r for r in self.monitor.list() if r["url"] == link["url"]), None)
        return {**link, "run": run}
