"""Read-only, explicitly activated GitHub Actions workflow-run monitoring.

Only exact github.com/{owner}/{repo}/actions/runs/{run_id} links are allowed.
The monitor NEVER discovers runs from LLM suggestions or launches actions.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import httpx


RUN_PATH = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]{0,18})/?$")
# Extract candidates from untrusted captured text. Only a fully validated
# GitHub run URL is eligible for Ollama to choose; the model cannot invent one.
RUN_LINK_IN_TEXT = re.compile(
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    r"/actions/runs/[1-9][0-9]{0,18}/?"
)


def extract_run_urls(text: str) -> list[str]:
    urls = set()
    for match in RUN_LINK_IN_TEXT.finditer(text):
        before = text[match.start() - 1:match.start()]
        after = text[match.end():match.end() + 1]
        if before and (before.isalnum() or before in "/@._-"):
            continue
        if after and (after.isalnum() or after in "/?&#_%@-"):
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


class GitHubRequestError(GitHubMonitorError):
    def __init__(self, code: str, *, retry_at: float = 0, permanent: bool = False):
        super().__init__(code)
        self.retry_at = retry_at
        self.permanent = permanent


def rate_limit_retry_at(response: httpx.Response) -> float:
    now = time.time()
    remaining = response.headers.get("x-ratelimit-remaining")
    retry = response.headers.get("retry-after", "")
    reset = response.headers.get("x-ratelimit-reset", "")
    if retry.isascii() and retry.isdecimal() and len(retry) <= 10:
        return now + int(retry)
    if remaining == "0" and reset.isascii() and reset.isdecimal() and len(reset) <= 12:
        return max(now + 1, float(reset) + 1)
    return now + 60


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
    if not RUN_LINK_IN_TEXT.fullmatch(value):
        raise GitHubMonitorError("github_run_link_required")
    parts = urlsplit(value)
    if (parts.scheme != "https" or parts.netloc != "github.com" or
            parts.query or parts.fragment):
        raise GitHubMonitorError("github_run_link_required")
    match = RUN_PATH.fullmatch(parts.path)
    if not match or match[1].startswith(".") or match[2].startswith("."):
        raise GitHubMonitorError("github_run_link_required")
    return RunAddress(match[1], match[2], int(match[3]))


def github_cli_json(*arguments):
    """Run a validated read-only query using the existing GitHub CLI session."""
    executable = shutil.which("gh.exe" if os.name == "nt" else "gh")
    if executable is None or not os.path.isabs(executable):
        return None
    try:
        result = subprocess.run(
            [executable, *arguments],
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
                 "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "GH_DEBUG": "", "GH_HOST": "github.com"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            encoding="utf-8",
        )
        return json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def read_run_with_cli(address: RunAddress) -> dict | None:
    return github_cli_json("api", "--hostname", "github.com", "--method", "GET",
                           f"repos/{address.owner}/{address.repo}/actions/runs/{address.run_id}",
                           "--jq", "{id,status,conclusion,html_url,name,run_attempt,head_sha}")


def read_run(address: RunAddress, *, client: httpx.Client | None = None,
             expected_head: str | None = None) -> dict:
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
        if response.status_code in {403, 429}:
            raise GitHubRequestError("github_rate_limit_or_access_denied",
                                     retry_at=rate_limit_retry_at(response))
        data = None
        if response.status_code == 404 and not token and client is None:
            data = read_run_with_cli(address)
        if data is None and response.status_code in {401, 404, 410}:
            raise GitHubRequestError("github_run_unavailable", permanent=True)
        if data is None:
            response.raise_for_status()
            data = response.json()
    except GitHubRequestError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise GitHubMonitorError("github_request_failed") from exc
    if not isinstance(data, dict) or data.get("id") != address.run_id:
        raise GitHubMonitorError("unexpected_github_run_id")
    if expected_head is not None and data.get("head_sha") != expected_head:
        raise GitHubMonitorError("github_run_head_mismatch")
    status = data.get("status")
    conclusion = data.get("conclusion")
    if (not isinstance(status, str) or status not in STATUSES or
            (conclusion is not None and (not isinstance(conclusion, str) or conclusion not in CONCLUSIONS))):
        raise GitHubMonitorError("invalid_github_run_status")
    if (status == "completed") != (conclusion is not None):
        raise GitHubMonitorError("inconsistent_run_state")
    html_url = data.get("html_url")
    if not isinstance(html_url, str) or parse_run_url(html_url) != address:
        raise GitHubMonitorError("unexpected_github_run_url")
    name = data.get("name")
    attempt = data.get("run_attempt")
    if attempt is not None and (type(attempt) is not int or not 1 <= attempt < 2**31):
        raise GitHubMonitorError("invalid_github_run_attempt")
    return {"status": status, "conclusion": conclusion,
            "name": name[:160] if isinstance(name, str) else "GitHub Actions",
            "run_attempt": attempt or 0}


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
        self.poll_pull_requests = None
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS watched_github_runs (
                url TEXT PRIMARY KEY, status TEXT NOT NULL,
                conclusion TEXT, name TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', checked_at REAL NOT NULL DEFAULT 0,
                next_check REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
                notified INTEGER NOT NULL DEFAULT 0
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(watched_github_runs)")}
            for name in ("error_notified", "failures", "run_attempt", "minimum_attempt", "rerun_deadline"):
                if name not in columns:
                    db.execute(f"ALTER TABLE watched_github_runs ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
            db.execute("""CREATE TABLE IF NOT EXISTS github_poll_pause (
                id INTEGER PRIMARY KEY CHECK(id=1), until REAL NOT NULL
            )""")
        self.thread = threading.Thread(target=self._loop, daemon=True,
                                       name="GitHubActionsReadOnlyMonitor")
        if start_thread:
            self.thread.start()

    def watch(self, url: str) -> str:
        address = parse_run_url(url)
        with self.lock, self.store.connect() as db:
            self.enroll(db, address.url, restart_inactive=True)
        self.wakeup.set()
        return address.url

    @staticmethod
    def enroll(db, url: str, *, restart_inactive: bool = False, retry_error: bool = False,
               rerun: bool = False, refresh_completed: bool = False):
        db.execute("""INSERT OR IGNORE INTO watched_github_runs
                    (url,status,name) VALUES (?, 'PENDING', '')""", (url,))
        if rerun:
            db.execute("""UPDATE watched_github_runs SET active=1,status='PENDING',conclusion=NULL,
                next_check=0,error='',failures=0,notified=0,error_notified=0,
                minimum_attempt=max(2,run_attempt+1),rerun_deadline=?
                WHERE url=? AND active=0 AND status IN ('completed','ERROR')""",
                (time.time() + 300, url))
        elif refresh_completed:
            db.execute("""UPDATE watched_github_runs SET active=1,status='PENDING',conclusion=NULL,next_check=0
                WHERE url=? AND active=0 AND status='completed'""", (url,))
        if restart_inactive or retry_error:
            db.execute("""UPDATE watched_github_runs SET active=1, status='PENDING',
                next_check=0, error='', failures=0, error_notified=0,minimum_attempt=0,rerun_deadline=0
                WHERE url=? AND active=0 AND (status='ERROR' OR (? AND status<>'completed'))""",
                (url, restart_inactive))

    def unwatch(self, url: str):
        address = parse_run_url(url)
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE watched_github_runs SET active=0 WHERE url=?",
                       (address.url,))

    def list(self, url: str | None = None) -> list[dict]:
        where = " WHERE url=?" if url else ""
        with self.lock, self.store.connect() as db:
            rows = db.execute("""SELECT url,status,conclusion,name,error,checked_at,
                active,notified,error_notified,run_attempt FROM watched_github_runs""" +
                where + " ORDER BY rowid DESC", (url,) if url else ()).fetchall()
        return [{
            "url": r[0], "status": r[1], "conclusion": r[2], "name": r[3],
            "error": r[4], "checked_at": r[5], "active": bool(r[6]),
            "notified": bool(r[7]), "error_notified": bool(r[8]), "run_attempt": r[9]
        } for r in rows]

    def mark_notified(self, url: str):
        with self.lock, self.store.connect() as db:
            db.execute("UPDATE watched_github_runs SET notified=1 WHERE url=?", (url,))

    def take_notification(self, url: str, status: str) -> bool:
        column = "notified" if status == "completed" else "error_notified"
        with self.lock, self.store.connect() as db:
            return db.execute(f"""UPDATE watched_github_runs SET {column}=1
                WHERE url=? AND status=? AND {column}=0 AND active=0
                AND status IN ('completed','ERROR')""", (url, status)).rowcount == 1

    def poll_once(self):
        """May be called from tests; never call on the GUI thread."""
        now = time.time()
        with self.lock, self.store.connect() as db:
            pause = db.execute("SELECT until FROM github_poll_pause WHERE id=1").fetchone()
            if pause and pause[0] > now:
                return
            rows = db.execute("""SELECT url,failures,minimum_attempt,rerun_deadline FROM watched_github_runs
                WHERE active=1 AND next_check<=?
                ORDER BY next_check ASC LIMIT 10""", (now,)).fetchall()
        for url, failures, minimum_attempt, deadline in rows:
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
                retry_at = getattr(exc, "retry_at", 0)
                retry = failures < 2 and not getattr(exc, "permanent", False)
                next_check = max(retry_at, time.time() + self.interval * 2**min(failures, 2))
                with self.lock, self.store.connect() as db:
                    db.execute("""UPDATE watched_github_runs SET status='ERROR', error=?,
                        checked_at=?, next_check=?, failures=?, active=? WHERE url=? AND active=1""",
                        (str(exc), time.time(), next_check, failures + 1, int(retry), url))
                    if retry_at:
                        db.execute("""INSERT INTO github_poll_pause VALUES (1, ?)
                            ON CONFLICT(id) DO UPDATE SET until=max(until,excluded.until)""",
                            (max(retry_at, next_check),))
                if retry_at:
                    break
                continue
            if result["run_attempt"] < minimum_attempt:
                expired = time.time() >= deadline
                with self.lock, self.store.connect() as db:
                    db.execute("""UPDATE watched_github_runs SET status=?,error=?,active=?,
                        checked_at=?,next_check=? WHERE url=? AND active=1""",
                        ("ERROR" if expired else "PENDING", "github_rerun_not_found" if expired else "",
                         int(not expired), time.time(), time.time() + min(self.interval, 10), url))
                continue
            finished = result["status"] == "completed"
            with self.lock, self.store.connect() as db:
                db.execute("""UPDATE watched_github_runs SET status=?,
                    conclusion=?, name=?, error='', checked_at=?, next_check=?,
                    active=?, failures=0,
                    notified=CASE WHEN ?>max(run_attempt,1) THEN 0 ELSE notified END,
                    run_attempt=?,minimum_attempt=0,rerun_deadline=0
                    WHERE url=? AND active=1""",
                    (result["status"], result["conclusion"], result["name"],
                     time.time(), time.time()+self.interval,
                     0 if finished else 1, result["run_attempt"], result["run_attempt"], url))
        if self.poll_pull_requests and not self.stop_event.is_set():
            with self.store.connect() as db:
                pause = db.execute("SELECT until FROM github_poll_pause WHERE id=1").fetchone()
            if not pause or pause[0] <= time.time():
                self.poll_pull_requests()

    def _loop(self):
        while not self.stop_event.is_set():
            self.poll_once()
            self.wakeup.wait(min(self.interval, 5))
            self.wakeup.clear()

    def shutdown(self):
        self.stop_event.set()
        self.wakeup.set()
        if self.thread.is_alive():
            self.thread.join(timeout=24)
