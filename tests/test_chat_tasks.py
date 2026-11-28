"""Offline tests: no real Ollama, no SSH, and no browser auto-send."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from worker.chat_sync import ChatSnapshot, ChatStore
from worker.chat_task_classifier import (
    ChatTaskClassifier, ClassificationError, assemble_context
)
from worker.chat_tasks import ChatTaskEngine, identity


def profile(root):
    location = root / "ollama-profiles.json"
    location.write_text(json.dumps({
        "active": "local", "profiles": [{
            "name": "local", "url": "http://127.0.0.1:11434",
            "model": "qwen3.5:4b", "timeout_seconds": 10, "auth_env": None,
        }]
    }), encoding="utf-8")
    return location


def messages(last_text="Bitte den NAS-Befehl überprüfen"):
    return [
        {"role": "user", "message_id": "u1", "text": "Prüfe NAS", "complete": True},
        {"role": "assistant", "message_id": "a1", "text": last_text, "complete": True},
    ]


def snapshot(tab=19, reply="Fertig", suffix="1", complete=True, generating=False):
    return ChatSnapshot.model_validate({
        "tab_id": tab, "conversation_id": "chat-123" if tab==19 else "chat-456",
        "title": "Test chat", "generating": generating,
        "messages": [
            {"role": "user", "message_id": "u"+suffix,
             "text": "Prüfe meinen NAS-ZFS-Pool", "complete": True},
            {"role": "assistant", "message_id": "a"+suffix,
             "text": reply, "complete": complete},
        ]
    })


def client_with_answer(answer, records):
    def handler(request):
        records.append(request)
        return httpx.Response(200, json={"message": {
            "content": json.dumps({"github_run_url": None, **answer}, ensure_ascii=False)}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def wait_for(predicate, timeout=3.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("classifier_did_not_finish")


def test_classifier_gets_full_chat_context_and_strict_json():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        requests=[]
        response={"action":"REVIEW_COMMAND",
                  "title":"Befehl auf NAS prüfen",
                  "reason":"Ausführung wird ausdrücklich vorgeschlagen"}
        with client_with_answer(response, requests) as client:
            classifier=ChatTaskClassifier(profile(root), client)
            result=classifier.classify(messages("Auf dem NAS prüfen:\n```bash\nzpool status\n```"))
        assert result.action=="REVIEW_COMMAND"
        assert result.model=="qwen3.5:4b"
        body=json.loads(requests[0].content)
        context=json.loads(body["messages"][1]["content"])
        assert [m["role"] for m in context["conversation"]]==["user","assistant"]
        assert "zpool status" in context["conversation"][1]["text"]
        assert context["conversation"][0]["text"]=="Prüfe NAS"
        assert body["think"] is False and body["stream"] is False
        assert "WAIT_GITHUB_ACTIONS" in body["format"]["properties"]["action"]["enum"]


@pytest.mark.parametrize("bad", [
    {"action":"DELETE_ALL","title":"Gefährlich","reason":"falsch"},
    {"action":"NO_ACTION","title":"","reason":"falsch"},
    {"action":"NO_ACTION","title":"Okay","reason":"hi","execute":True},
    {"action":"NO_ACTION","title":"Okay","reason":""},
])
def test_reject_invalid_model_decisions(bad):
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        with client_with_answer(bad, []) as client:
            classifier=ChatTaskClassifier(profile(root), client)
            with pytest.raises(ClassificationError):
                classifier.classify(messages())


def test_requested_powershell_command_is_a_reviewable_task():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        requests = []
        decision = {
            "action": "REVIEW_COMMAND",
            "title": "PowerShell-Befehl unter Windows prüfen",
            "reason": "Konkreter ausführbarer Befehl auf Benutzerwunsch"
        }
        context = [
            {"role": "user", "message_id": "u1",
             "text": "Gib mir einen kleinen powershell befehl, der was sinnfreies ausliest.",
             "complete": True},
            {"role": "assistant", "message_id": "a1",
             "text": (
                 "```powershell\\n"
                 "Get-CimInstance Win32_OperatingSystem | "
                 "Select-Object Caption, Version, LastBootUpTime\\n"
                 "```\\n\\nLiest Windows-Version und den letzten Systemstart aus."
             ), "complete": True}
        ]
        with client_with_answer(decision, requests) as client:
            result = ChatTaskClassifier(profile(root), client).classify(context)
        assert result.action == "REVIEW_COMMAND"
        assert result.model == "qwen3.5:4b"
        body = json.loads(requests[0].content)
        system = body["messages"][0]["content"]
        actual = json.loads(body["messages"][1]["content"])["conversation"]
        assert "PowerShell, Bash, CMD" in system
        assert "even if the reply never explicitly says" in system
        assert "Get-CimInstance Win32_OperatingSystem" in actual[-1]["text"]
        assert "Gib mir einen kleinen powershell befehl" in actual[-2]["text"]
        assert "never execute" in system.lower() or "not permission to execute" in system.lower()


def test_explained_command_is_not_automatically_requested_for_execution():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        requests = []
        decision = {
            "action": "NO_ACTION",
            "title": "PowerShell-Befehl erklärt",
            "reason": "Nur Bedeutung des vorhandenen Codes erläutert"
        }
        context = [
            {"role": "user", "message_id": "u1",
             "text": "Was bedeutet der PowerShell-Befehl Get-CimInstance?",
             "complete": True},
            {"role": "assistant", "message_id": "a1",
             "text": "Der Befehl liest Systeminformationen. Beispiel, nicht ausführen:\\n"
                     "```powershell\\nGet-CimInstance Win32_OperatingSystem\\n```",
             "complete": True}
        ]
        with client_with_answer(decision, requests) as client:
            result = ChatTaskClassifier(profile(root), client).classify(context)
        assert result.action == "NO_ACTION"
        instruction = json.loads(requests[0].content)["messages"][0]["content"]
        assert "NOT permission to execute" in instruction
        assert "NO_ACTION" in instruction


def test_classifier_prompt_distinguishes_finished_development_from_pending_user_test():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        requests=[]
        response={"action":"USER_INPUT_REQUIRED",
                  "title":"GUI aktualisieren und testen",
                  "reason":"Der Assistent verlangt einen manuellen Test"}
        with client_with_answer(response, requests) as client:
            result=ChatTaskClassifier(profile(root),client).classify(
                messages("Phase 2 fertig. Aktualisiere bitte die GUI und teste sie."))
        assert result.action=="USER_INPUT_REQUIRED"
        instruction=json.loads(requests[0].content)["messages"][0]["content"]
        assert "GUI update" in instruction
        assert "not NO_ACTION" in instruction


def test_requires_completed_final_assistant_and_reports_truncation():
    with pytest.raises(ClassificationError, match="no_completed"):
        assemble_context([{"role":"assistant","text":"still typing","complete":False}])
    older=[{"role":"user","text":"x"*80000,"complete":True},
           {"role":"assistant","text":"y"*20000,"complete":True},
           {"role":"user","text":"new","complete":True},
           {"role":"assistant","text":"new answer","complete":True}]
    packed,truncated=assemble_context(older)
    assert truncated is True
    assert packed[-1]["text"]=="new answer"
    assert sum(len(m["text"]) for m in packed)<=90000


def test_manual_last_reply_analysis_and_no_action_are_persisted():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store=ChatStore(root/"db.sqlite3")
        store.put(snapshot(reply="blub"))
        records=[]
        answer={"action":"NO_ACTION","title":"Keine weitere Aktion",
                "reason":"Nur eine kurze Antwort"}
        with client_with_answer(answer, records) as client:
            engine=ChatTaskEngine(store,ChatTaskClassifier(profile(root), client))
            try:
                engine.tick()  # Baseline, no inference of old answer.
                assert engine.ledger.list()==[]
                assert engine.enqueue(19,manual=True)
                wait_for(lambda: engine.ledger.list() and
                         engine.ledger.list()[0]["status"]=="DONE")
                row=engine.ledger.list()[0]
                assert row["action"]=="NO_ACTION"
                assert row["title"]=="Keine weitere Aktion"
                assert row["model"]=="qwen3.5:4b"
                assert len(records)==1
                engine.tick()
                assert len(records)==1
            finally:
                engine.shutdown()


def test_new_completed_answers_are_classified_once_and_tabs_independent():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store=ChatStore(root/"db.sqlite3")
        store.put(snapshot(tab=19))
        store.put(snapshot(tab=27))
        calls=[]
        answer={"action":"USER_INPUT_REQUIRED","title":"Datei hochladen",
                "reason":"ChatGPT fordert eine Datei"}
        with client_with_answer(answer,calls) as client:
            engine=ChatTaskEngine(store,ChatTaskClassifier(profile(root),client))
            try:
                engine.tick()
                assert len(engine.ledger.list())==0
                store.put(snapshot(tab=19,suffix="2",reply="Bitte die Datei hochladen."))
                store.put(snapshot(tab=27,suffix="2",reply="Bitte die Datei hochladen."))
                engine.tick()
                wait_for(lambda: len([r for r in engine.ledger.list()
                                     if r["status"]=="DONE"])==2)
                assert len(calls)==2
                for _ in range(6):
                    engine.tick()
                assert len(calls)==2
                assert len({r["conversation_id"] for r in engine.ledger.list()})==2
            finally:
                engine.shutdown()


def test_first_completed_answer_after_observed_generation_is_automatically_classified():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        store = ChatStore(root / "db.sqlite3")
        store.put(snapshot(suffix="2", complete=False, generating=True))
        calls = []
        with client_with_answer({
            "action": "NO_ACTION", "title": "Fertig",
            "reason": "Keine weitere Aufgabe"}, calls) as client:
            engine = ChatTaskEngine(store, ChatTaskClassifier(profile(root), client))
            try:
                engine.tick()  # First ever observation occurs during generation.
                assert engine.ledger.list() == []
                store.put(snapshot(suffix="2", complete=True, generating=False))
                engine.tick()
                wait_for(lambda: engine.ledger.list() and
                         engine.ledger.list()[0]["status"] == "DONE")
                assert len(calls) == 1
            finally:
                engine.shutdown()


def test_incomplete_and_generating_snapshots_never_enqueue():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store=ChatStore(root/"db.sqlite3")
        store.put(snapshot())
        calls=[]
        with client_with_answer({
            "action":"NO_ACTION","title":"Nichts","reason":"Kein Bedarf"}, calls) as client:
            engine=ChatTaskEngine(store,ChatTaskClassifier(profile(root),client))
            try:
                engine.tick()
                store.put(snapshot(suffix="2",complete=False,generating=True))
                engine.tick()
                assert not engine.enqueue(19,manual=True)
                assert engine.ledger.list()==[]
                assert calls==[]
                store.put(snapshot(suffix="2",complete=True,generating=False))
                engine.tick()
                wait_for(lambda: len([r for r in engine.ledger.list()
                                     if r["status"]=="DONE"])==1)
            finally:
                engine.shutdown()


def test_model_failure_is_visible_and_retryable_without_raw_chat_text():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store=ChatStore(root/"db.sqlite3")
        store.put(snapshot())
        def broken(request):
            return httpx.Response(503, text="secret-response-must-not-be-persisted")
        with httpx.Client(transport=httpx.MockTransport(broken)) as client:
            engine=ChatTaskEngine(store,ChatTaskClassifier(profile(root),client))
            try:
                assert engine.enqueue(19,manual=True)
                wait_for(lambda: engine.ledger.list() and
                         engine.ledger.list()[0]["status"]=="ERROR")
                row=engine.ledger.list()[0]
                assert "secret" not in row["reason"]
                assert row["reason"]=="ollama_unavailable_or_invalid_response"
                assert engine.enqueue(19,manual=True)
            finally:
                engine.shutdown()


def test_stale_chat_results_are_not_presented_as_actionable():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store=ChatStore(root/"db.sqlite3")
        store.put(snapshot())
        def delayed(request):
            store.remove(19)
            return httpx.Response(200, json={"message":{"content":json.dumps({
                "action":"REVIEW_COMMAND","title":"Befehl prüfen","reason":"Code",
                "github_run_url":None
            })}})
        with httpx.Client(transport=httpx.MockTransport(delayed)) as client:
            engine=ChatTaskEngine(store,ChatTaskClassifier(profile(root),client))
            try:
                assert engine.enqueue(19,manual=True)
                wait_for(lambda: engine.ledger.list() and
                         engine.ledger.list()[0]["status"]=="STALE")
                assert engine.ledger.list()[0]["action"]==""
            finally:
                engine.shutdown()
