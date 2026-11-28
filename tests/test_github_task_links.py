"""Offline tests for GitHub-run proposal and per-task consent."""
import hashlib
import tempfile
from pathlib import Path

import httpx
import pytest

from worker.chat_sync import ChatSnapshot, ChatStore
from worker.chat_task_classifier import TaskDecision
from worker.chat_tasks import TaskLedger, identity
from worker.github_run_monitor import GitHubMonitorError, GitHubRunMonitor
from worker.github_task_links import TaskRunLinks, find_run_url

URL = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"
OTHER = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46178698618"


def snap(reply, tab_id=8, conversation_id="chat-one"):
    return ChatSnapshot.model_validate({
        "tab_id":tab_id, "conversation_id":conversation_id, "title":"Test chat",
        "generating":False,
        "messages":[
            {"role":"user","message_id":"user-1","text":"Beobachte den GitHub-Run",
             "complete":True},
            {"role":"assistant","message_id":"assistant-1","text":reply,
             "complete":True},
        ],
    })


def setup(folder, reply, **kwargs):
    store=ChatStore(Path(folder)/"chat.sqlite")
    store.put(snap(reply,**kwargs))
    ledger=TaskLedger(store)
    chat=store.list()[0]
    messages=store.messages(chat["tab_id"])
    assert ledger.begin(chat["tab_id"], chat["conversation_id"], messages[-1])
    task_id=identity(chat["conversation_id"], messages[-1])
    ledger.update(task_id, "DONE", TaskDecision("WAIT_GITHUB_ACTIONS",
                  "Workflow prüfen","GitHub Actions abwarten","qwen3.5:4b",False))
    monitor=GitHubRunMonitor(store,start_thread=False)
    links=TaskRunLinks(store,monitor)
    return store,ledger,monitor,links,chat,messages,task_id


def test_exact_one_run_link_in_final_assistant_answer():
    assert find_run_url("Workflow: "+URL) == (URL, "unique_assistant_run_link")
    assert find_run_url(URL+" und "+URL) == (URL, "unique_assistant_run_link")


@pytest.mark.parametrize("answer,reason",[
    ("GitHub ist fertig.", "no_run_link_in_last_answer"),
    (URL+" und "+OTHER, "ambiguous_run_links"),
    ("https://github.com.evil.test/x/y/actions/runs/12", "no_run_link_in_last_answer"),
    (URL+"?access_token=secret", "no_run_link_in_last_answer"),
    ("https://github.com/x/y/actions/runs/1/attempts/1", "no_run_link_in_last_answer"),
])
def test_reject_missing_ambiguous_and_unsafe_run_links(answer,reason):
    assert find_run_url(answer) == (None,reason)


def test_proposal_is_persisted_without_any_network_or_enrollment():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,URL)
        try:
            task=ledger.list()[0]
            assert links.propose(task,chat,messages)
            assert links.get(task_id)["url"]==URL
            assert links.get(task_id)["approved"] is False
            assert monitor.list()==[]
            assert links.propose(task,chat,messages)
            assert monitor.list()==[]
        finally:
            monitor.shutdown()


def test_approval_enrolls_only_exact_current_task_run_url():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,URL)
        try:
            assert links.propose(ledger.list()[0],chat,messages)
            with pytest.raises(GitHubMonitorError,match="proposal_missing_or_changed"):
                links.approve(task_id,expected_url=OTHER)
            assert monitor.list()==[]
            assert links.approve(task_id,expected_url=URL)==URL
            assert links.status(task_id)["approved"]
            assert links.latest_approved_for_conversation(
                chat["conversation_id"])["url"] == URL
            assert links.latest_approved_for_conversation("another-chat") is None
            assert monitor.list()[0]["url"]==URL
            assert monitor.list()[0]["status"]=="PENDING"
        finally:
            monitor.shutdown()


def test_changed_answer_or_conversation_blocks_approval():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,URL)
        try:
            assert links.propose(ledger.list()[0],chat,messages)
            store.put(snap("Andere Antwort"))
            with pytest.raises(GitHubMonitorError,match="origin_answer_changed"):
                links.approve(task_id,expected_url=URL)
            assert monitor.list()==[]
            store.put(snap(URL,conversation_id="chat-different"))
            with pytest.raises(GitHubMonitorError,match="origin_chat_not_active"):
                links.approve(task_id,expected_url=URL)
        finally:
            monitor.shutdown()


def test_stale_or_unclassified_task_cannot_create_proposal():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,URL)
        try:
            task=ledger.list()[0]
            assert not links.propose({**task,"action":"NO_ACTION"},chat,messages)
            assert not links.propose({**task,"status":"ERROR"},chat,messages)
            assert not links.propose(task,{**chat,"online":False},messages)
            assert not links.propose(task,chat,messages[:-1])
            assert links.get(task_id) is None
        finally:
            monitor.shutdown()


def test_link_from_older_turn_does_not_trigger_proposal():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,"Kein Link in letzter Antwort")
        try:
            messages[0]["text"]="Vorheriger GitHub-Link: "+URL
            assert not links.propose(ledger.list()[0],chat,messages)
            assert links.get(task_id) is None
        finally:
            monitor.shutdown()


def test_completed_run_status_is_visible_for_approved_task():
    with tempfile.TemporaryDirectory() as folder:
        store,ledger,monitor,links,chat,messages,task_id=setup(folder,URL)
        try:
            links.propose(ledger.list()[0],chat,messages)
            links.approve(task_id,expected_url=URL)
            with store.connect() as db:
                db.execute("""UPDATE watched_github_runs
                    SET status='completed',conclusion='success',active=0
                    WHERE url=?""", (URL,))
            status=links.status(task_id)
            assert status["run"]["status"]=="completed"
            assert status["run"]["conclusion"]=="success"
            assert status["run"]["active"] is False
        finally:
            monitor.shutdown()
