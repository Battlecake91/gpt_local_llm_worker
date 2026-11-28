"""Offline tests for Ollama-picked GitHub run URL with deterministic source checks."""
import hashlib
import json
import tempfile
from pathlib import Path

import httpx
import pytest

from worker.chat_sync import ChatStore, ChatSnapshot
from worker.chat_task_classifier import ChatTaskClassifier, ClassificationError, TaskDecision
from worker.chat_tasks import TaskLedger, identity
from worker.github_run_monitor import GitHubRunMonitor, extract_run_urls
from worker.github_task_links import TaskRunLinks

A = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179755016"
B = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"
FAKE = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/999999999"


def profile(folder):
    path = Path(folder) / "ollama.json"
    path.write_text(json.dumps({"active": "local", "profiles": [{
        "name": "local", "url": "http://127.0.0.1:11434",
        "model": "qwen3.5:4b", "timeout_seconds": 15, "auth_env": None
    }]}), encoding="utf-8")
    return path


def turns():
    return [
        {"role": "user", "message_id": "u1", "text": "Starte bitte Tests", "complete": True},
        {"role": "assistant", "message_id": "a1",
         "text": "Früherer Testlauf: " + A + "\nAnderer: " + B, "complete": True},
        {"role": "user", "message_id": "u2", "text": "Warte auf den zuerst genannten Testlauf",
         "complete": True},
        {"role": "assistant", "message_id": "a2",
         "text": "Bitte überwache den zuerst genannten Workflow, bis er fertig ist.",
         "complete": True},
    ]


def decision(url):
    return {
        "action": "WAIT_GITHUB_ACTIONS", "title": "GitHub-Workflow abwarten",
        "reason": "Vorheriger Testlauf wird überwacht", "github_run_url": url,
    }


def classify(folder, response, messages=None):
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": json.dumps(response)}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = ChatTaskClassifier(profile(folder), client).classify(messages or turns())
    return result, requests[0]


def test_ollama_selects_prior_assistant_run_with_multiple_candidates():
    with tempfile.TemporaryDirectory() as folder:
        result, body = classify(folder, decision(A))
    assert result.github_run_url == A
    assert body["format"]["properties"]["github_run_url"]["type"] == ["string", "null"]
    data = json.loads(body["messages"][1]["content"])
    assert sorted(data["candidate_run_urls"]) == sorted([A, B])
    assert "earlier assistant turn's URL" in body["messages"][0]["content"]


def test_hallucinated_run_fails_closed_without_losing_task():
    with tempfile.TemporaryDirectory() as folder:
        result, _ = classify(folder, decision(FAKE))
    assert result.action == "WAIT_GITHUB_ACTIONS"
    assert result.github_run_url is None
    assert "nicht belegt" in result.reason


def test_other_actions_cannot_carry_github_run_url():
    with tempfile.TemporaryDirectory() as folder:
        response = {**decision(A), "action": "NO_ACTION"}
        result, _ = classify(folder, response)
    assert result.action == "NO_ACTION"
    assert result.github_run_url is None


def test_only_user_supplied_url_not_selectable():
    with tempfile.TemporaryDirectory() as folder:
        messages = [
            {"role": "user", "message_id": "u1", "text": "Bitte prüfe " + A, "complete": True},
            {"role": "assistant", "message_id": "a1",
             "text": "Ich kann den Link nicht verifizieren.", "complete": True}
        ]
        result, _ = classify(folder, decision(A), messages)
        assert result.action == "WAIT_GITHUB_ACTIONS"
        assert result.github_run_url is None


def test_empty_candidate_list_rejects_llm_link_without_error():
    with tempfile.TemporaryDirectory() as folder:
        messages = [
            {"role": "user", "message_id": "u1",
             "text": "Bitte überwache GitHub", "complete": True},
            {"role": "assistant", "message_id": "a1",
             "text": "Workflow abwarten.", "complete": True}
        ]
        result, request = classify(folder, decision(FAKE), messages)
        assert result.action == "WAIT_GITHUB_ACTIONS"
        assert result.github_run_url is None
        data = json.loads(request["messages"][1]["content"])
        assert data["candidate_run_urls"] == []


def test_markdown_formatted_model_run_is_canonicalized():
    with tempfile.TemporaryDirectory() as folder:
        result, _ = classify(folder, decision(f"[Workflow]({A})"))
    assert result.action == "WAIT_GITHUB_ACTIONS"
    assert result.github_run_url == A
    assert "nicht belegt" not in result.reason


def test_backtick_formatted_model_run_is_canonicalized():
    with tempfile.TemporaryDirectory() as folder:
        result, _ = classify(folder, decision(f"`{A}`"))
    assert result.github_run_url == A


def test_markdown_link_to_unlisted_run_is_not_accepted():
    with tempfile.TemporaryDirectory() as folder:
        result, _ = classify(folder, decision(f"[Workflow]({FAKE})"))
    assert result.action == "WAIT_GITHUB_ACTIONS"
    assert result.github_run_url is None
    assert "nicht belegt" in result.reason


def test_valid_earlier_link_can_be_proposed_and_approved_without_network():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "chat.sqlite")
        store.put(ChatSnapshot.model_validate({
            "tab_id": 5, "conversation_id": "chat-1", "title": "Tests",
            "generating": False, "messages": turns()
        }))
        ledger = TaskLedger(store)
        chat = store.list()[0]
        messages = store.messages(5)
        assert ledger.begin(5, "chat-1", messages[-1])
        task_id = identity("chat-1", messages[-1])
        ledger.update(task_id, "DONE", TaskDecision(
            "WAIT_GITHUB_ACTIONS", "Tests abwarten", "GitHub", "qwen3.5:4b",
            False, A))
        monitor = GitHubRunMonitor(store, start_thread=False)
        try:
            links = TaskRunLinks(store, monitor)
            task = ledger.list()[0]
            assert task["github_run_url"] == A
            assert links.propose(task, chat, messages)
            assert links.get(task_id)["url"] == A
            assert monitor.list() == []
            assert links.approve(task_id, expected_url=A) == A
            assert monitor.list()[0]["url"] == A
        finally:
            monitor.shutdown()


def test_old_schema_migrates_and_persists_new_column():
    with tempfile.TemporaryDirectory() as folder:
        store = ChatStore(Path(folder) / "old.sqlite")
        with store.connect() as db:
            db.execute("""CREATE TABLE chat_tasks (
                task_id TEXT PRIMARY KEY, tab_id INTEGER NOT NULL,
                conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                answer_sha256 TEXT NOT NULL, status TEXT NOT NULL,
                action TEXT NOT NULL DEFAULT '',title TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',model TEXT NOT NULL DEFAULT '',
                truncated INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
                notified INTEGER NOT NULL DEFAULT 0
            )""")
        ledger = TaskLedger(store)
        with store.connect() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(chat_tasks)")}
        assert "github_run_url" in columns
        assert ledger.list() == []


def test_run_url_extractor_rejects_query_and_false_domains():
    assert extract_run_urls(A + "?token=secret") == []
    assert extract_run_urls("https://github.com.evil.example/x/y/actions/runs/123") == []
    assert extract_run_urls(A) == [A]
