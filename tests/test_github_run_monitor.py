"""Isolated GitHub Actions monitor tests. No real GitHub requests."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import httpx
import pytest

from worker.chat_sync import ChatStore
from worker import github_run_monitor
from worker.github_run_monitor import (
    GitHubMonitorError, GitHubRunMonitor, parse_run_url, read_run
)

URL = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46178698618"
API = "https://api.github.com/repos/Battlecake91/gpt_local_llm_worker/actions/runs/46178698618"


@pytest.mark.parametrize("bad", [
    "http://github.com/x/y/actions/runs/1",
    "https://github.com.evil.example/x/y/actions/runs/1",
    "https://github.com@evil.example/x/y/actions/runs/1",
    "https://github.com/x/y/actions/runs/1?token=foo",
    "https://github.com/x/y/actions/runs/1#fragment",
    "https://github.com/x/y/actions/workflows/test.yml",
    "https://github.com/x/y/actions/runs/0",
    "https://github.com/x/y/actions/runs/not-a-number",
    "https://github.com/x/y/actions/runs/1/attempts/1",
    "https://github.com:443/x/y/actions/runs/1",
    "file:///tmp/my.json",
    "https://api.github.com/repos/x/y/actions/runs/1",
    ""
])
def test_reject_untrusted_and_ambiguous_github_urls(bad):
    with pytest.raises(GitHubMonitorError):
        parse_run_url(bad)


def test_exact_github_run_url_and_api_mapping():
    parsed = parse_run_url(URL)
    assert parsed.url == URL
    assert parsed.api_url == API
    assert parsed.owner == "Battlecake91"
    assert parsed.repo == "gpt_local_llm_worker"
    assert parsed.run_id == 46178698618


def mock_client(*, status="in_progress", conclusion=None, code=200, run_id=46178698618):
    requests = []

    def handler(req):
        requests.append(req)
        if code != 200:
            return httpx.Response(code, json={"message": "unavailable"})
        return httpx.Response(200, json={
            "id": run_id, "html_url": URL, "status": status,
            "conclusion": conclusion, "name": "Worker regression tests"
        })

    return httpx.Client(transport=httpx.MockTransport(handler)), requests


@pytest.mark.parametrize("explicit_token", [True, False])
@pytest.mark.parametrize("matching", [True, False])
def test_private_run_cli_fallback_is_exact_and_uses_same_validation(tmp_path, monkeypatch, explicit_token, matching):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    if explicit_token:
        monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    client, requests = mock_client(code=404)
    monkeypatch.setattr(github_run_monitor.httpx, "Client", lambda **_: client)
    executable = str(tmp_path / "gh")
    monkeypatch.setattr(github_run_monitor.shutil, "which", lambda name: executable)
    calls = []

    def gh(args, **kwargs):
        calls.append(args)
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps({
            "id": 46178698618 if matching else 1, "html_url": URL,
            "status": "completed", "conclusion": "failure",
        }))

    monkeypatch.setattr(github_run_monitor.subprocess, "run", gh)
    if explicit_token:
        with pytest.raises(GitHubMonitorError, match="github_run_unavailable"):
            read_run(parse_run_url(URL))
        assert calls == []
        assert requests[0].headers["Authorization"] == "Bearer test-token"
    else:
        if matching:
            assert read_run(parse_run_url(URL))["conclusion"] == "failure"
        else:
            with pytest.raises(GitHubMonitorError, match="unexpected_github_run_id"):
                read_run(parse_run_url(URL))
        assert calls[0][:7] == [executable, "api", "--hostname", "github.com", "--method", "GET",
                                "repos/Battlecake91/gpt_local_llm_worker/actions/runs/46178698618"]


def test_monitor_never_fetches_until_explicitly_enrolled():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "db.sqlite3")
        client, requests = mock_client()
        with client:
            monitor = GitHubRunMonitor(store, client=client, start_thread=False)
            try:
                monitor.poll_once()
                assert requests == []
                assert monitor.list() == []
            finally:
                monitor.shutdown()


def test_one_explicit_run_polls_read_only_and_stores_state():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "db.sqlite3")
        client, requests = mock_client()
        with client:
            monitor = GitHubRunMonitor(store, client=client, start_thread=False)
            try:
                assert monitor.watch(URL) == URL
                monitor.poll_once()
                assert len(requests) == 1
                assert requests[0].method == "GET"
                assert requests[0].url == API
                row = monitor.list()[0]
                assert row["status"] == "in_progress"
                assert row["conclusion"] is None
                assert row["active"]
                assert row["name"] == "Worker regression tests"
                monitor.poll_once()
                assert len(requests) == 1  # Rate-limited poll interval
            finally:
                monitor.shutdown()


def test_completed_run_stops_automatically_and_is_persisted():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "db.sqlite3")
        client, requests = mock_client(status="completed", conclusion="failure")
        with client:
            monitor = GitHubRunMonitor(store, client=client, start_thread=False)
            try:
                monitor.watch(URL)
                monitor.poll_once()
                item = monitor.list()[0]
                assert item["status"] == "completed"
                assert item["conclusion"] == "failure"
                assert item["active"] is False
                monitor.poll_once()
                assert len(requests) == 1
                monitor.mark_notified(URL)
                assert monitor.list()[0]["notified"] is True
            finally:
                monitor.shutdown()
        # State is durable, but completed runs never restart polling on GUI restart.
        replacement = GitHubRunMonitor(store, start_thread=False)
        try:
            assert replacement.list()[0]["active"] is False
        finally:
            replacement.shutdown()


def test_invalid_response_is_visible_without_false_completion():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "db.sqlite3")
        client, requests = mock_client(run_id=42)
        with client:
            monitor = GitHubRunMonitor(store, client=client, start_thread=False)
            try:
                monitor.watch(URL)
                monitor.poll_once()
                item = monitor.list()[0]
                assert item["status"] == "ERROR"
                assert item["error"] == "unexpected_github_run_id"
                assert item["active"] is True
                assert item["conclusion"] is None
                monitor.unwatch(URL)
                assert monitor.list()[0]["active"] is False
            finally:
                monitor.shutdown()


def test_github_api_errors_are_retried_without_leaking_body():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "db.sqlite3")
        client, requests = mock_client(code=503)
        with client:
            monitor = GitHubRunMonitor(store, client=client, start_thread=False)
            try:
                monitor.watch(URL)
                monitor.poll_once()
                item = monitor.list()[0]
                assert item["status"] == "ERROR"
                assert item["error"] == "github_request_failed"
                assert item["active"] is True
                assert len(requests) == 1
            finally:
                monitor.shutdown()


def test_reject_foreign_html_url_or_inconsistent_conclusion():
    address = parse_run_url(URL)
    client, _ = mock_client(status="in_progress", conclusion="success")
    with client:
        with pytest.raises(GitHubMonitorError, match="inconsistent_run_state"):
            read_run(address, client=client)

    def handler(req):
        return httpx.Response(200, json={
            "id": address.run_id, "status": "completed", "conclusion": "success",
            "html_url": "https://evil.example/x/y/actions/runs/1",
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubMonitorError):
            read_run(address, client=client)


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_terminal_notification_is_claimed_once_across_restarts(tmp_path, conclusion):
    store = ChatStore(tmp_path / "runs.sqlite")
    client, requests = mock_client(status="completed", conclusion=conclusion)
    with client:
        monitor = GitHubRunMonitor(store, client=client, start_thread=False)
        monitor.watch(URL)
        monitor.poll_once()
        assert monitor.list()[0]["conclusion"] == conclusion
        assert monitor.take_notification(URL, "completed")
        monitor.shutdown()
        replacement = GitHubRunMonitor(store, client=client, start_thread=False)
        replacement.watch(URL)
        replacement.poll_once()
        assert not replacement.take_notification(URL, "completed")
        assert len(requests) == 1
        replacement.shutdown()


def test_rate_limit_pauses_other_runs_and_unavailable_run_notifies_once(tmp_path):
    store = ChatStore(tmp_path / "runs.sqlite")
    calls = []

    def handler(request):
        calls.append(request)
        return (httpx.Response(429, headers={"Retry-After": "120"}) if len(calls) == 1
                else httpx.Response(404))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monitor = GitHubRunMonitor(store, client=client, start_thread=False)
        other = URL.rsplit("/", 1)[0] + "/55"
        monitor.watch(URL)
        monitor.watch(other)
        monitor.poll_once()
        monitor.poll_once()
        assert len(calls) == 1
        with store.connect() as db:
            db.execute("UPDATE github_poll_pause SET until=0")
            db.execute("UPDATE watched_github_runs SET next_check=0")
        monitor.poll_once()
        assert monitor.take_notification(URL, "ERROR")
        assert not monitor.take_notification(URL, "ERROR")
        assert not monitor.take_notification(URL, "completed")
        assert len(calls) == 3
        monitor.shutdown()
