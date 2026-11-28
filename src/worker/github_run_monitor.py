"""Read-only, explicitly activated GitHub Actions workflow-run monitoring.

Only exact github.com/{owner}/{repo}/actions/runs/{run_id} links are allowed.
The monitor NEVER discovers runs from LLM suggestions or launches actions.
"""
from __future__ import annotations

import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import httpx


RUN_PATH = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]{0,18})/?$")
# Extract candidates from untrusted captured text. Only a fully validated
# GitHub run URL is eligible for Ollama to choose; the model cannot invent one.
RUN_LINK_IN_TEXT = re.compile(
    r"https://github\\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    r"/actions/runs/[1-9][0-9]{0,18}/?"
)


def extract_run_urls(text: str) -> list[str]:
    urls = set()
    for match in RUN_LINK_IN_TEXT.finditer(text):
        before = text[match.start() - 1:match.start()]
        after = text[match.end():match.end() + 1]
        if before and (before.isalnum() or before in "/@._-"):
            continue
        if after and (after.isalnum() or after in "/?&#"):
            continue
        try:
            urls.add(parse_run_url(match.group()).url)
        except GitHubMonitorError:
            continue
    return sorted(urls)


STATUSES = {"queued", "in_progress", "waiting", "pending", "requested", "completed"}
CONCLUSIONS = {"success", "failure", "cancelled", "skipped", "timed_out",
               "action_required", "neutral", "startup_failure", "stale"}


class GitHubMonitorError(ValueError):
    pass


@dataclass(frozen=True)
class RunAddress:
    owner: str
    repo: str
    run_id: int

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}/actions/runs/{self.run_id}"

    @property
    def api_url(self) -> str:
        return (f"https://api.github.com/repos/{quote(self.owner)}/"
                f"{quote(self.repo)}/actions/runs/{self.run_id}")


def parse_run_url(value: str) -> RunAddress:
    if not isinstance(value, str) or len(value) > 400:
        raise GitHubMonitorError("invalid_run_url")
    parts = urlsplit(value)
    if (parts.scheme != "https" or parts.netloc != "github.com" or
            parts.query or parts.fragment):
        raise GitHubMonitorError("github_run_link_required")
    match = RUN_PATH.fullmatch(parts.path)
    if not match or match[1].startswith(".") or match[2].startswith("."):
        raise GitHubMonitorError("github_run_link_required")
    return RunAddress(match[1], match[2], int(match[3]))


def read_run(address: RunAddress, *, client: httpx.Client | None = None) -> dict:
    token = os.environ.get("GITHUB_TOKEN", "")
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "gpt-local-llm-worker-readonly"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        if client is None:
            with httpx.Client(trust_env=False, follow_redirects=False) as session:
                response = session.get(address.api_url, headers=headers, timeout=12)
        else:
            response = client.get(address.api_url, headers=headers, timeout=12,
                                  follow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GitHubMonitorError("github_request_failed") from exc
    if not isinstance(data, dict) or data.get("id") != address.run_id:
        raise GitHubMonitorError("unexpected_github_run_id")
    status = data.get("status")
    conclusion = data.get("conclusion")
    if status not in STATUSES or (conclusion is not None and conclusion not in CONCLUSIONS):
        raise GitHubMonitorError("invalid_github_run_status")
    if status != "completed" and conclusion is not None:
        raise GitHubMonitorError("inconsistent_run_state")
    html_url = data.get("html_url")
    if not isinstance(html_url, str) or parse_run_url(html_url) != address:
        raise GitHubMonitorError("unexpected_github_run_url")
    name = data.get("name")
    return {"status": status, "conclusion": conclusion,
            "name": name[:160] if isinstance(name, str) else "GitHub Actions"}


class GitHubRunMonitor:
    """Background polling with SQLite persistence and explicit per-run enrollment."""

    def __init__(self, store, *, interval: float = 45.0, client: httpx.Client | None = None,
                 start_thread: bool = True):
        self.store = store
        self.interval = max(5.0, interval)
        self.client = client
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.wakeup = threading.Event()
        with self.store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS watched_github_runs (
                url TEXT PRIMARY KEY, status TEXT NOT NULL,
                conclusion TEXT, name TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', checked_at REAL NOT NULL DEFAULT 0,
                next_check REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
                notified INTEGER NOT NULL DEFAULT 0
            )""")
        self.thread = threading.Thread(target=self._loop, daemon=True,
                                       name="GitHubActionsReadOnlyMonitor")
        if start_thread:
            self.thread.start()

    def watch(self, url: str) -> str:
        address = parse_run_url(url)
        with self.lock, self.store.connect() as db:
            db.execute("""INSERT INTO watched_github_runs
                (url,status,conclusion,name,next_check,active,notified)
                VALUES (?, 'PENDING', NULL, '', 0, 1, 0)
                ON CONFLICT(url) DO UPDATE SET active=1, next_check=0,
                status='PENDING', conclusion=NULL, error='', notified=0""",
                (address.url,))
        self.wakeup.set()
        return address.url

    def unwatch(self, url: str):
        address = parse_run_url(url)
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE watched_github_runs SET active=0 WHERE url=?",
                       (address.url,))

    def list(self) -> list[dict]:
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT url,status,conclusion,name,error,checked_at,
                active,notified FROM watched_github_runs ORDER BY rowid DESC LIMIT 100""").fetchall()
        return [{
            "url": r[0], "status": r[1], "conclusion": r[2], "name": r[3],
            "error": r[4], "checked_at": r[5], "active": bool(r[6]),
            "notified": bool(r[7])
        } for r in rows]

    def mark_notified(self, url: str):
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE watched_github_runs SET notified=1 WHERE url=?", (url,))

    def poll_once(self):
        """May be called from tests; never call on the GUI thread."""
        now = time.time()
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT url FROM watched_github_runs
                WHERE active=1 AND next_check<=?
                ORDER BY next_check ASC LIMIT 10""", (now,)).fetchall()
        for (url,) in rows:
            if self.stop_event.is_set():
                return
            with self.lock, self.store.connect() as db:
                still_active = db.execute(
                    "SELECT active FROM watched_github_runs WHERE url=?", (url,)).fetchone()
            if not still_active or not still_active[0]:
                continue
            try:
                result = read_run(parse_run_url(url), client=self.client)
            except GitHubMonitorError as exc:
                with self.lock, self.store.connect() as db:
                    db.execute("""UPDATE watched_github_runs SET status='ERROR', error=?,
                        checked_at=?, next_check=? WHERE url=? AND active=1""",
                        (str(exc), time.time(), time.time()+self.interval, url))
                continue
            finished = result["status"] == "completed"
            with self.lock, self.store.connect() as db:
                db.execute("""UPDATE watched_github_runs SET status=?,
                    conclusion=?, name=?, error='', checked_at=?, next_check=?,
                    active=? WHERE url=? AND active=1""",
                    (result["status"], result["conclusion"], result["name"],
                     time.time(), time.time()+self.interval,
                     0 if finished else 1, url))

    def _loop(self):
        while not self.stop_event.is_set():
            self.poll_once()
            self.wakeup.wait(min(self.interval, 5))
            self.wakeup.clear()

    def shutdown(self):
        self.stop_event.set()
        self.wakeup.set()
        if self.thread.is_alive():
            self.thread.join(timeout=14)
