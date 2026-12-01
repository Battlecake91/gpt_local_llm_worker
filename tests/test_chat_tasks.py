"""Offline tests: no real Ollama, no SSH, and no browser auto-send."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from worker.chat_sync import ChatSnapshot, ChatStore, create_app
from worker.chat_task_classifier import (
    ChatTaskClassifier, ClassificationError, TaskDecision, assemble_context
)
from worker.chat_tasks import ChatTaskEngine, TaskLedger, identity
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.task_dashboard import task_view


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


def snapshot(tab=19, reply="Fertig", suffix="1", complete=True, generating=False, observed=False):
    return ChatSnapshot.model_validate({
        "tab_id": tab, "conversation_id": "chat-123" if tab==19 else "chat-456",
        "title": "Test chat", "generating": generating,
        "completed_message_id": "a"+suffix if observed else None,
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
                store.put(snapshot(tab=19,suffix="2",reply="Bitte die Datei hochladen.",observed=True))
                store.put(snapshot(tab=27,suffix="2",reply="Bitte die Datei hochladen.",observed=True))
                engine.tick()
                wait_for(lambda: len([r for r in engine.ledger.list()
                                     if r["status"]=="DONE"])==2)
                assert len(calls)==2
                store.put(snapshot(tab=19,suffix="2",reply="Bitte die Datei hochladen.",observed=True))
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
                store.put(snapshot(suffix="2", complete=True, generating=False, observed=True))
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
                store.put(snapshot(suffix="2",complete=True,generating=False,observed=True))
                engine.tick()
                wait_for(lambda: len([r for r in engine.ledger.list()
                                     if r["status"]=="DONE"])==1)
            finally:
                engine.shutdown()


def test_completion_survives_an_intermediate_snapshot_of_the_same_answer(tmp_path):
    store = ChatStore(tmp_path / "test.sqlite")
    reply = "Die Analyse ist abgeschlossen."
    store.put(snapshot(reply=reply, observed=True))
    store.put(snapshot(reply=reply, complete=False))
    records = []
    with client_with_answer({"action": "NO_ACTION", "title": "Fertig", "reason": "Abgeschlossen"}, records) as client:
        engine = ChatTaskEngine(store, ChatTaskClassifier(profile(tmp_path), client))
        try:
            engine.tick()
            assert engine.ledger.list() == []
            store.put(snapshot(reply=reply))
            engine.tick()
            wait_for(lambda: engine.ledger.list()[0]["status"] == "DONE")
            engine.tick()
            assert len(records) == 1
        finally:
            engine.shutdown()


def test_legacy_pending_completion_migrates_once_without_changing_old_schema(tmp_path):
    path = tmp_path / "test.sqlite"
    store = ChatStore(path)
    store.put(snapshot())
    message = store.messages(19)[-1]
    event = (19, "chat-123", message["message_id"], message["sha256"])
    with store.connect() as db:
        db.execute("""CREATE TABLE chat_completions (tab_id INTEGER, conversation_id TEXT,
            message_id TEXT, sha256 TEXT, PRIMARY KEY(tab_id,conversation_id,message_id,sha256))""")
        db.execute("INSERT INTO chat_completions VALUES (?,?,?,?)", event)
    reopened = ChatStore(path)
    assert reopened.completions() == [event]
    reopened.acknowledge_completion(event)
    assert ChatStore(path).completions() == []


def test_fresh_stable_reply_is_automatically_analyzed_without_a_stop_completion_marker(tmp_path, monkeypatch):
    now = 0
    monkeypatch.setattr("worker.chat_sync.monotonic", lambda: now)
    store = ChatStore(tmp_path / "test.sqlite")
    command = "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model"
    answer = f"```powershell\n{command}\n```"
    previous = snapshot(reply=answer)
    latest = snapshot(reply=answer, suffix="2")
    active = latest.model_copy(update={"document_nonce": "1" * 36, "observed_prompt_id": "u2",
        "messages": [previous.messages[0].model_copy(update={"text": "Gib mir einen PowerShell-Befehl."}),
                     previous.messages[1], latest.messages[0].model_copy(update={"text": "wiederholen"}),
                     latest.messages[1]],
    })
    records = []
    with client_with_answer({"action": "NO_ACTION", "title": "Fertig", "reason": "Abgeschlossen"}, records) as client:
        engine = ChatTaskEngine(store, ChatTaskClassifier(profile(tmp_path), client))
        try:
            store.put(active)
            engine.tick()
            assert engine.ledger.list() == []
            now = 1
            store.put(active)
            engine.tick()
            assert engine.ledger.list() == []
            now = 2.1
            store.put(active)
            engine.tick()
            wait_for(lambda: engine.ledger.list()[0]["status"] == "DONE")
            decision, = engine.ledger.list()
            assert decision["message_id"] == "a2"
            assert decision["action"] == "REVIEW_COMMAND"
            assert decision["commands"][0]["text"] == command
            now = 5
            store.put(active)
            engine.tick()
            assert len(records) == 1
            assert store.completions() == []
        finally:
            engine.shutdown()


def test_observed_reply_requires_matching_user_and_stable_document(tmp_path, monkeypatch):
    now = 0
    monkeypatch.setattr("worker.chat_sync.monotonic", lambda: now)
    store = ChatStore(tmp_path / "test.sqlite")
    complete = snapshot().model_copy(update={"document_nonce": "1" * 36})
    for update in ({"observed_prompt_id": "other"}, {"observed_prompt_id": "u1", "document_nonce": None},
                   {"observed_prompt_id": "u1", "generating": True}):
        with pytest.raises(ValueError, match="invalid_observed_reply"):
            store.put(complete.model_copy(update=update))
    store.put(complete)
    now = 3
    store.put(complete)
    assert store.completions() == []
    first = complete.model_copy(update={"observed_prompt_id": "u1"})
    store.put(first)
    now = 6
    edited = snapshot(reply="Andere Fassung").model_copy(update={
        "observed_prompt_id": "u1", "document_nonce": "1" * 36,
    })
    store.put(edited)
    assert store.completions() == []
    now = 9
    reloaded = edited.model_copy(update={"document_nonce": "2" * 36})
    store.put(reloaded)
    assert store.completions() == []
    store.put(reloaded.model_copy(update={"observed_prompt_id": None}))
    now = 12
    store.put(reloaded)
    assert store.completions() == []


def test_accepted_snapshots_capture_a_new_appended_pair_without_browser_completion_signals(tmp_path, monkeypatch):
    """The UI already syncs complete replies even if neither completion signal arrives."""
    now = 0.0
    monkeypatch.setattr("worker.chat_sync.monotonic", lambda: now)
    store = ChatStore(tmp_path / "test.sqlite")
    base = snapshot(reply="Gleicher Text").model_copy(update={
        "document_nonce": "1" * 36, "capture_state": "tracking",
    })
    latest = snapshot(reply="Gleicher Text", suffix="2")
    appended = base.model_copy(update={"messages": base.messages + latest.messages})
    records = []
    token = "test-token-for-chat-bridge".ljust(40, "x")
    with (client_with_answer({"action":"NO_ACTION","title":"Fertig","reason":"Abgeschlossen"}, records) as client,
          TestClient(create_app(store, token, "a" * 32)) as bridge):
        def push(data):
            result = bridge.post("/v2/snapshot", json=data.model_dump(),
                                 headers={"Authorization": "Bearer " + token})
            assert result.status_code == 200

        engine = ChatTaskEngine(store, ChatTaskClassifier(profile(tmp_path), client))
        try:
            push(base)
            now = 5
            push(base)
            engine.tick()
            assert not engine.ledger.list()
            push(appended)
            now = 6
            push(appended)
            engine.tick()
            assert not engine.ledger.list()
            now = 8
            push(appended)
            engine.tick()
            wait_for(lambda: engine.ledger.list() and engine.ledger.list()[0]["status"] == "DONE")
            assert [task["message_id"] for task in engine.ledger.list()] == ["a2"]
            now = 12
            push(appended)
            engine.tick()
            assert len(records) == 1
        finally:
            engine.shutdown()


@pytest.mark.parametrize("scenario", ["reload", "history_prepend", "cancelled", "changed_ancestry"])
def test_accepted_snapshot_ancestry_does_not_capture_history_or_cancelled_replies(tmp_path, monkeypatch, scenario):
    now = 0.0
    monkeypatch.setattr("worker.chat_sync.monotonic", lambda: now)
    store = ChatStore(tmp_path / "test.sqlite")
    base = snapshot().model_copy(update={"document_nonce": "1" * 36, "capture_state": "tracking"})
    latest = snapshot(suffix="2")
    store.put(base)
    now = 5
    store.put(base)
    candidate = base.model_copy(update={"messages": base.messages + latest.messages})
    if scenario == "reload":
        candidate = candidate.model_copy(update={"document_nonce": "2" * 36})
    elif scenario == "history_prepend":
        candidate = candidate.model_copy(update={"messages": latest.messages + base.messages})
    elif scenario == "cancelled":
        candidate = candidate.model_copy(update={"capture_state": "cancelled"})
    else:
        changed = base.messages[1].model_copy(update={"text": "Alter Turn wurde ersetzt"})
        candidate = candidate.model_copy(update={"messages": [base.messages[0], changed] + latest.messages})
    store.put(candidate)
    now = 10
    store.put(candidate)
    assert store.completions() == []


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


def structured(action, **fields):
    return {"action": action, "title": "Aufgabe", "reason": "Grund",
            "summary": "Ziel der Aufgabe", "required_input": None,
            "suggested_next_step": "Nächster Schritt", "commands": [], "risk": None, **fields}


@pytest.mark.parametrize("valid", [False, True])
def test_ssh_test_batch_is_recognized_without_ollama(tmp_path, valid):
    payload = {"schema_version": 1, "kind": "ssh_batch", "request_id": "probe-1", "target": "ssh-test",
               "working_directory": "/tmp", "description": "Fixture",
               "commands": [{"id": "read", "command": "uptime", "timeout_seconds": 5}]}
    if not valid:
        payload["commands"] = []
    records = []
    with client_with_answer(structured("NO_ACTION"), records) as client:
        classifier = ChatTaskClassifier(profile(tmp_path), client, ssh_test=True)
        decision = classifier.classify(messages("```json\n" + json.dumps(payload) + "\n```"))
    assert records == []
    assert decision.action == "REVIEW_COMMAND" and decision.requires_user_approval
    assert [command.risk for command in decision.commands] == (["LOW"] if valid else [])


@pytest.mark.parametrize("linked", [False, True])
def test_pr_ci_gate_ignores_inline_metadata_and_does_not_need_ollama(tmp_path, linked):
    checks = "https://github.com/acme/heating/pull/8/checks"
    pr = f"[Pull Request #8 – CI-Status]({checks})" if linked else "Pull Request #8 – CI-Status"
    answer = (
        "Die Tests prüfen, dass `ManuellAktiv=false` ausbleibt.\n"
        f"CI-Prüfung\n{pr}\nCommit `cfd37bf2b0e7da154af63bd12d41aa5529b06b4b`\n"
        "Geändert wurden `Heizung_Kaskade.js` und `test_bathroom_cascade_manual.js`.\n"
        "Sobald die CI grün ist, müssen wir das Kaskadenskript aktualisieren."
    )
    requests = []
    with client_with_answer(structured("REVIEW_COMMAND"), requests) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert not requests
    assert result.action == "WAIT_GITHUB_ACTIONS" and result.run_resolution == "pull_request"
    assert result.github_pull_checks_url == (checks if linked else None)
    assert result.github_run_url is None and not result.commands


@pytest.mark.parametrize("referral", ["", "?utm_source=chatgpt.com"])
def test_extracts_pull_checks_for_requested_ci_without_using_repository_actions(tmp_path, referral):
    repo = "https://github.com/acme/heating"
    answer = (
        "Pull Request #9 ist erstellt.\n\n"
        f"[PR #9 – Timeout-Wiederherstellung]({repo}/pull/9{referral})\n\n"
        f"Bitte den [CI-Workflow überwachen]({repo}/actions{referral}) "
        "und das Ergebnis mit `grün` oder `rot` melden."
    )
    requests = []
    with client_with_answer(structured("NO_ACTION"), requests) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert not requests
    assert result.action == "WAIT_GITHUB_ACTIONS" and result.run_resolution == "pull_request"
    assert result.github_pull_checks_url == repo + "/pull/9/checks"
    assert result.github_run_url is None


PR_COLOUR_REQUEST = (
    "Bei PR #10 sind zwei Regressionstests fehlgeschlagen.\n\n"
    "Die korrigierten Tests sind eingecheckt.\n\n"
    "CI für PR #10\n\n"
    "Bitte das Ergebnis mit `grün` oder `rot` melden.\n\n"
    "**Produktiv wurde weiterhin nichts verändert.**"
)


@pytest.mark.parametrize(("extra", "resolution", "expected_url"), [
    ("", "pull_request", None),
    ("\n[PR #10](https://github.com/acme/heating/pull/10)", "pull_request", None),
    ("\n[Run](https://github.com/acme/heating/actions/runs/10)", "unique",
     "https://github.com/acme/heating/actions/runs/10"),
])
def test_ci_colour_report_is_classified_before_ollama(tmp_path, extra, resolution, expected_url):
    requests = []
    with client_with_answer(structured("USER_INPUT_REQUIRED"), requests) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(PR_COLOUR_REQUEST + extra))
    assert not requests
    assert decision.action == "WAIT_GITHUB_ACTIONS"
    assert decision.required_input is None
    assert decision.run_resolution == resolution
    assert decision.github_run_url == expected_url
    assert decision.github_pull_checks_url == ("https://github.com/acme/heating/pull/10/checks" if "/pull/" in extra else None)


@pytest.mark.parametrize("answer", [
    "Bitte das Ergebnis mit `grün` oder `rot` melden.",
    "CI für PR #10\n\nBitte das Ergebnis mit `grün` oder `rot` melden.\n\nBitte lade auch das Foto hoch.",
    "CI für PR #10\n\nBitte das Ergebnis nicht mit `grün` oder `rot` melden.",
])
def test_colour_words_alone_do_not_override_the_actual_user_action(tmp_path, answer):
    requests = []
    with client_with_answer(structured("USER_INPUT_REQUIRED", required_input="Bitte um benötigte Eingabe."), requests) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert len(requests) == 1
    assert decision.action == "USER_INPUT_REQUIRED"


def test_colour_report_with_run_and_no_pr_reference_is_still_ci(tmp_path):
    run = "https://github.com/acme/build/actions/runs/10"
    requests = []
    with client_with_answer(structured("USER_INPUT_REQUIRED"), requests) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(
            f"[Workflow-Run]({run})\n\nAntworte ausschließlich mit **rot** oder **grün**."
        ))
    assert not requests
    assert decision.action == "WAIT_GITHUB_ACTIONS" and decision.github_run_url == run


@pytest.mark.parametrize(("links", "checks"), [
    ("[CI für PR #10](https://github.com/acme/heating/actions?utm_source=chatgpt.com)",
     "https://github.com/acme/heating/pull/10/checks"),
    ("[CI für PR #10](https://github.com/acme/heating/actions)",
     "https://github.com/acme/heating/pull/10/checks"),
    ("[CI-Übersicht](https://github.com/acme/heating/actions)", None),
    ("[CI für PR #10 oder PR #11](https://github.com/acme/heating/actions)", None),
    ("[CI für PR #10](https://github.com/acme/heating/actions)\n"
     "[CI für PR #10](https://github.com/other/heating/actions)", None),
])
def test_ci_colours_bind_actions_overview_to_pr_named_in_anchor(tmp_path, links, checks):
    answer = PR_COLOUR_REQUEST.replace("CI für PR #10", links)
    requests = []
    with client_with_answer(structured("USER_INPUT_REQUIRED"), requests) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert not requests
    assert decision.action == "WAIT_GITHUB_ACTIONS" and decision.run_resolution == "pull_request"
    assert decision.github_pull_checks_url == checks
    assert decision.github_run_url is None


def test_current_saved_ci_colour_request_is_repaired_without_guessing_a_run(tmp_path):
    store = ChatStore(tmp_path / "saved.sqlite")
    store.put(snapshot(reply=PR_COLOUR_REQUEST))
    ledger = TaskLedger(store)
    message = store.messages(19)[-1]
    key = identity("chat-123", message)
    assert ledger.begin(19, "chat-123", message)
    ledger.update(key, "DONE", TaskDecision(
        "USER_INPUT_REQUIRED", "CI-Ergebnis melden", "Ergebnis fehlt", "fixture", False,
        required_input="grün oder rot melden",
    ))
    ledger.repair_current_ci_tasks()
    task, = ledger.list()
    assert task["task_id"] == key and task["action"] == "WAIT_GITHUB_ACTIONS"
    assert not ledger.pending_user_actions()
    view = task_view(task, None)
    assert view["headline"] == "PR-Checks abwarten"
    assert "GitHub-Link" in view["next_step"]
    assert view["url"] is None and not view["can_approve"]


FINISHED_RUN = "https://github.com/acme/heating/actions/runs/46702913944"
CI_DONE = (
    f"CI bestanden [Heating regression #30]({FINISHED_RUN}) ist grün. "
    "Damit sind die Regressionstests für die beschleunigte Sollwertübernahme bestanden.\n\n"
    "**PR #11 ist gemergt.** Neuer Master-Stand: `dd78bdc2df4cf93260c872aa930cc595c41df8c1`.\n\n"
    "Damit sind die drei wichtigsten Korrekturen bereit für das gemeinsame Deployment:\n\n"
    "- Wiederherstellung nach Zigbee-Timeouts.\n"
    "- Konsistente aktive Raumauswahl.\n"
    "- Beschleunigte Stellwertübernahme bei geändertem Raumsollwert.\n\n"
    "Beim Deployment müssen wir fünf ioBroker-Skripte und den Snapshot-Collector aktualisieren. "
    "Dabei wird die produktive Publisher-Freigabe ausdrücklich erhalten.\n\n"
    "Die schnellere Zeitplanübertragung und die weitere Verbesserung der Fehlerklassifikation sind noch offen. "
    "Die bisherigen Änderungen sind automatisiert getestet, aber noch nicht auf dem NAS installiert."
)


@pytest.mark.parametrize("tracking", ["", "?utm_source=chatgpt.com"])
def test_completed_ci_with_open_development_is_continuation_without_ollama(tmp_path, tracking):
    requests = []
    answer = CI_DONE.replace(FINISHED_RUN, FINISHED_RUN + tracking)
    conversation = messages(answer)
    conversation[0]["text"] = "grün"
    with client_with_answer(structured("WAIT_GITHUB_ACTIONS"), requests) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(conversation)
    assert not requests
    assert decision.action == "CONTINUE_REQUIRED" and decision.title == "Dann weiter"
    assert decision.suggested_next_step == (
        "Die schnellere Zeitplanübertragung und die weitere Verbesserung der Fehlerklassifikation weiterbearbeiten."
    )
    assert decision.github_run_url is None and not decision.requires_user_approval


@pytest.mark.parametrize(("answer", "action"), [
    (f"CI bestanden [Workflow]({FINISHED_RUN}) ist grün.", "NO_ACTION"),
    (CI_DONE + "\n\nBitte bestätige das produktive Deployment.", "USER_INPUT_REQUIRED"),
    (CI_DONE + "\n\n[Neuer PR](https://github.com/acme/heating/pull/12)\n\n"
     "Bitte den CI-Workflow überwachen und grün oder rot melden.", "WAIT_GITHUB_ACTIONS"),
])
def test_completed_ci_preserves_explicit_user_and_next_ci_actions(tmp_path, answer, action):
    with client_with_answer(structured("USER_INPUT_REQUIRED", required_input="Freigabe erteilen"), []) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert decision.action == action
    if action == "WAIT_GITHUB_ACTIONS":
        assert decision.github_run_url is None
        assert decision.github_pull_checks_url == "https://github.com/acme/heating/pull/12/checks"


@pytest.mark.parametrize("approved", [False, True])
def test_current_completed_ci_repairs_stale_monitor_proposal_only_if_unapproved(tmp_path, approved):
    store = ChatStore(tmp_path / "saved.sqlite")
    turn = snapshot(reply=CI_DONE)
    turn.messages[0].text = "grün"
    store.put(turn)
    ledger = TaskLedger(store)
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    messages = store.messages(19)
    answer = messages[-1]
    key = identity("chat-123", answer)
    assert ledger.begin(19, "chat-123", answer)
    ledger.update(key, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "Überwachen", "Fixture", "", False, github_run_url=FINISHED_RUN,
        run_resolution="selected",
    ))
    assert links.propose(ledger.list()[0], store.list()[0], messages)
    if approved:
        assert links.approve(key, expected_url=FINISHED_RUN) == FINISHED_RUN
    ledger.repair_current_ci_tasks()
    task, = ledger.list()
    assert task["task_id"] == key
    if approved:
        assert task["action"] == "WAIT_GITHUB_ACTIONS" and links.get(key)["approved"]
    else:
        assert task["action"] == "CONTINUE_REQUIRED" and links.get(key) is None
        view = task_view(task, None)
        assert view["headline"] == "Dann weiter" and view["can_approve"] is False


@pytest.mark.parametrize("observed", [False, True])
def test_current_pr_link_is_restored_on_resync_without_browser_completion(tmp_path, observed):
    store = ChatStore(tmp_path / "saved.sqlite")
    store.put(snapshot(reply=PR_COLOUR_REQUEST))
    ledger = TaskLedger(store)
    original = store.messages(19)[-1]
    original_key = identity("chat-123", original)
    assert ledger.begin(19, "chat-123", original)
    ledger.update(original_key, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "PR-Checks abwarten", "Link fehlt", "fixture", False,
        run_resolution="pull_request",
    ))
    enriched = PR_COLOUR_REQUEST.replace(
        "CI für PR #10", "[CI für PR #10](https://github.com/acme/heating/actions)")
    store.put(snapshot(reply=enriched, observed=observed))
    updated = store.messages(19)[-1]
    ledger.repair_current_ci_tasks()
    ledger.repair_current_ci_tasks()
    tasks = {row["task_id"]: row for row in ledger.list()}
    assert tasks[original_key]["github_pull_checks_url"] is None
    if observed:
        assert len(tasks) == 1
        assert store.completions()
    else:
        assert len(tasks) == 2
        row = tasks[identity("chat-123", updated)]
        assert row["github_pull_checks_url"] == "https://github.com/acme/heating/pull/10/checks"
        assert row["github_run_url"] is None
        assert not store.completions()


def test_inline_terminal_command_is_still_a_candidate(tmp_path):
    decision = structured("REVIEW_COMMAND", commands=["git status"], risk="LOW")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages(
            "Prüfe mit `git status` die Datei `test_bathroom_cascade_manual.js`."))
    assert [command.text for command in result.commands] == ["git status"]


def test_latest_saved_pr_review_is_corrected_without_reanalysis(tmp_path):
    store = ChatStore(tmp_path / "saved.sqlite")
    store.put(snapshot(reply="Pull Request #8 – CI-Status\nSobald die CI grün ist, geht es weiter."))
    ledger = TaskLedger(store)
    msg = store.messages(19)[-1]
    task_id = identity("chat-123", msg)
    assert ledger.begin(19, "chat-123", msg)
    ledger.update(task_id, "DONE", TaskDecision("REVIEW_COMMAND", "Befehl prüfen", "Alter Stand", "", False))
    assert ledger.pending_user_actions()
    ledger.repair_current_ci_tasks()
    task, = ledger.list()
    assert task["task_id"] == task_id and task["action"] == "WAIT_GITHUB_ACTIONS"
    assert not ledger.pending_user_actions()


def test_command_indices_reference_full_original_blocks_in_message_order(tmp_path):
    decision = structured("REVIEW_COMMAND", command_indices=[2, 1], risk="LOW")
    del decision["commands"]
    records = []
    commands = ["Get-Process | Select-Object Name", "uptime\nfree -h"]
    with client_with_answer(decision, records) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages(
            f"```powershell\n{commands[0]}\n```\n```bash\n{commands[1]}\n```"))
    assert [entry.text for entry in result.commands] == commands
    passed = json.loads(json.loads(records[0].content)["messages"][1]["content"])
    assert passed["command_candidates"] == [{"id": 1, "text": commands[0]}, {"id": 2, "text": commands[1]}]


@pytest.mark.parametrize("indices", [[2], [0], [1, 1], [True], ["1"]])
def test_invalid_command_indices_never_reference_a_command(tmp_path, indices):
    decision = structured("REVIEW_COMMAND", command_indices=indices)
    del decision["commands"]
    with client_with_answer(decision, []) as client:
        with pytest.raises(ClassificationError, match="invalid_command_indices"):
            ChatTaskClassifier(profile(tmp_path), client).classify(messages("```bash\nuptime\n```"))


def test_user_action_survives_extraneous_command_and_multiline_model_text(tmp_path):
    decision = structured("USER_INPUT_REQUIRED", title="GUI\nprüfen", reason="Ein Update\nist erforderlich.",
                          suggested_next_step="GUI aktualisieren.\nDanach öffnen.", commands=["invented"],
                          risk="HIGH", required_input_kind="MANUAL_STEP")
    records = []
    with client_with_answer(decision, records) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages("Aktualisiere bitte deine GUI."))
    assert result.title == "GUI prüfen"
    assert result.required_input == "GUI aktualisieren. Danach öffnen."
    assert result.required_input_kind == "MANUAL_STEP"
    assert not result.commands
    schema = json.loads(records[0].content)["format"]
    assert "required_input_kind" in schema["required"]
    assert "FILE_UPLOAD" in schema["properties"]["required_input_kind"]["enum"]


@pytest.mark.parametrize(("action", "kind"), [
    ("USER_INPUT_REQUIRED", "invented"),
    ("USER_INPUT_REQUIRED", {"type": "APPROVAL"}),
    ("NO_ACTION", "APPROVAL"),
])
def test_invalid_or_irrelevant_input_kind_is_discarded(tmp_path, action, kind):
    decision = structured(action, required_input="Entscheidung mitteilen", required_input_kind=kind)
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages())
    assert result.action == action and result.required_input_kind is None


def test_continuation_with_explicit_missing_input_is_a_user_question(tmp_path):
    decision = structured("CONTINUE_REQUIRED", required_input="Wähle eine Variante.")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages())
    assert result.action == "USER_INPUT_REQUIRED"
    assert result.required_input == "Wähle eine Variante."


@pytest.mark.parametrize(("prompt", "expected"), [
    ("Gib mir einen PowerShell-Befehl zur Hardware-Übersicht", "REVIEW_COMMAND"),
    ("Gib mir einen PowerShell-Befehl nur als Beispiel", "NO_ACTION"),
    ("Gib mir einen PowerShell-Befehl als Beispiel", "NO_ACTION"),
    ("Was bedeutet der PowerShell-Befehl?", "NO_ACTION"),
])
def test_one_source_from_an_explicit_command_request_survives_no_action(tmp_path, prompt, expected):
    turns = messages("```powershell\nGet-Process\n```")
    turns[0]["text"] = prompt
    with client_with_answer(structured("NO_ACTION"), []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(turns)
    assert result.action == expected


def test_required_action_stays_pending_after_notification_chat_removal_and_restart(tmp_path):
    store = ChatStore(tmp_path / "history.sqlite")
    store.put(snapshot())
    msg = store.messages(19)[-1]
    ledger = TaskLedger(store)
    assert ledger.begin(19, "chat-123", msg)
    key = identity("chat-123", msg)
    ledger.update(key, "DONE", TaskDecision("USER_INPUT_REQUIRED", "Update", "GUI aktualisieren",
                                           "", False, required_input="GUI aktualisieren"))
    assert ledger.pending_user_actions()[0]["chat_title"] == "Test chat"
    ledger.mark_notified(key)
    store.remove(19)
    ledger = TaskLedger(store)
    task, = ledger.pending_user_actions()
    assert task["notified"] and task["required_input"] == "GUI aktualisieren"
    assert task["chat_title"] == "Test chat"
    ledger.acknowledge_user_action(key)
    assert not TaskLedger(store).pending_user_actions()
    assert ledger.retry(19, "chat-123", msg)
    ledger.update(key, "DONE", TaskDecision("REVIEW_COMMAND", "Befehl prüfen", "Kommando", "", False))
    assert not ledger.pending_user_actions()[0]["notified"]


def test_notification_title_migration_matches_conversation_and_survives_tab_reuse(tmp_path):
    store = ChatStore(tmp_path / "history.sqlite")
    initial = snapshot()
    store.put(initial)
    message = store.messages(19)[-1]
    ledger = TaskLedger(store)
    assert ledger.begin(19, "chat-123", message)
    ledger.update(identity("chat-123", message), "DONE", TaskDecision(
        "CONTINUE_REQUIRED", "Prüfung fortsetzen", "Nächster Schritt offen", "", False,
    ))
    with store.connect() as db:
        db.execute("ALTER TABLE chat_tasks DROP COLUMN chat_title")
    ledger = TaskLedger(store)
    store.put(initial.model_copy(update={"title": "Anderer Chat", "conversation_id": "chat-new"}))
    task, = ledger.pending_user_actions()
    assert (task["chat_title"], task["conversation_id"]) == ("Test chat", "chat-123")


@pytest.mark.parametrize("repeat_request", ["wiederholen", "Wiederhole den PowerShell-Befehl."])
def test_requested_hardware_command_repeat_remains_reviewable_even_if_model_returns_no_action(tmp_path, repeat_request):
    command = "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model"
    answer = f"Hier ist der Befehl:\n```powershell\n{command}\n```"
    context = [{"role": role, "text": text, "complete": True} for role, text in [
        ("user", "Gib mir einen PowerShell-Befehl zur Hardware-Übersicht."),
        ("assistant", answer), ("user", repeat_request), ("assistant", answer),
    ]]
    records = []
    with client_with_answer(structured("NO_ACTION", reason="Der Befehl ist unverändert."), records) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(context)
    assert result.action == "REVIEW_COMMAND"
    assert [entry.text for entry in result.commands] == [command]
    assert result.requires_user_approval
    payload = json.loads(records[0].content)
    assert "Identical code" in payload["messages"][0]["content"]
    user_payload = json.loads(payload["messages"][1]["content"])
    assert user_payload["preceding_user_request"] == repeat_request
    assert user_payload["repeated_command_requested"] is True


@pytest.mark.parametrize(("initial_request", "repeat_request", "warning", "updated"), [
    ("Was macht dieser PowerShell-Befehl?", "wiederholen", "", False),
    ("Gib mir einen PowerShell-Befehl.", "Wiederhole die Erklärung.", "", False),
    ("Gib mir einen PowerShell-Befehl.", "wiederholen", "Beispiel, nicht ausführen.\n", False),
    ("Gib mir einen PowerShell-Befehl.", "wiederholen", "", True),
])
def test_repetition_guard_excludes_explanations_examples_and_different_code(
        tmp_path, initial_request, repeat_request, warning, updated):
    first = "Get-Process"
    previous = f"{warning}```powershell\n{first}\n```"
    answer = previous if not updated else previous.replace(first, "Get-Service")
    context = [{"role": role, "text": text, "complete": True} for role, text in [
        ("user", initial_request), ("assistant", previous),
        ("user", repeat_request), ("assistant", answer),
    ]]
    with client_with_answer(structured("NO_ACTION"), []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(context)
    assert result.action == "NO_ACTION"
    assert not result.commands


def test_identical_explanation_remains_no_action_if_model_treats_quoted_code_as_a_command(tmp_path):
    command = "Get-Process"
    answer = f"Der zitierte Befehl zeigt laufende Prozesse an.\n```powershell\n{command}\n```"
    context = [{"role": role, "text": text, "complete": True} for role, text in [
        ("user", "Was bedeutet dieser PowerShell-Befehl?"), ("assistant", answer),
        ("user", "Wiederhole die Erklärung."), ("assistant", answer),
    ]]
    with client_with_answer(structured("REVIEW_COMMAND", commands=[command], risk="LOW"), []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(context)
    assert result.action == "NO_ACTION"
    assert not result.commands
    assert not result.requires_user_approval


def test_command_analysis_preserves_full_powershell_and_ordered_bash(tmp_path):
    powershell = "Get-Service | Where-Object Status -eq Running"
    bash = "uptime\nfree -h\nsystemctl status jellyfin"
    answer = f"Auf dem NAS prüfen:\n```powershell\n{powershell}\n```\n```bash\n{bash}\n```"
    decision = structured("REVIEW_COMMAND", commands=[bash, powershell], risk="LOW")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client, allowed_hosts={"nas"}).classify(messages(answer))
    assert [(command.shell, command.text, command.risk) for command in result.commands] == [
        ("powershell", powershell, "LOW"), ("bash", bash, "LOW")]
    assert result.target == "nas"
    assert result.requires_user_approval


@pytest.mark.parametrize(("command", "expected"), [
    ("sudo systemctl status jellyfin", "HIGH"), ("Remove-Item ./data", "HIGH"),
    ("sudo zfs destroy tank/data", "HIGH"),
    ('ssh -t operator@nas "sudo zfs list; zfs destroy tank/data"', "HIGH"),
    ('ssh -o ProxyCommand=helper operator@nas "zfs list"', "UNKNOWN"),
    ('ssh -t operator@nas "sudo zfs list $(whoami)"', "HIGH"),
    ("helper --inspect", "UNKNOWN"), ("uptime > output", "UNKNOWN"),
    ("systemctl restart jellyfin", "MEDIUM"),
])
def test_model_cannot_lower_deterministic_risk(tmp_path, command, expected):
    decision = structured("REVIEW_COMMAND", commands=[command], risk="LOW")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client).classify(messages(
            f"```shell\n{command}\n```"))
    assert result.commands[0].risk == expected
    assert result.commands[0].risk_reason


@pytest.mark.parametrize(("command", "risk", "shell"), [
    ("zfs list", "LOW", "shell"),
    ("zpool status -v tank", "LOW", "shell"),
    ("sudo zfs list -o name,used,avail,refer,mountpoint", "MEDIUM", "shell"),
    ('ssh -t operator@nas "sudo zfs list -t all -o name,used,avail,refer,mountpoint,creation -s name"',
     "MEDIUM", "ssh"),
])
def test_known_zfs_reads_use_local_risk_even_if_model_reports_high(tmp_path, command, risk, shell):
    decision = structured("REVIEW_COMMAND", commands=[command], risk="HIGH")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client, allowed_hosts={"nas"}).classify(messages(command))
    assert (result.commands[0].risk, result.commands[0].shell) == (risk, shell)
    if shell == "ssh":
        assert result.target == "nas"
    assert result.requires_user_approval


@pytest.mark.parametrize("invented_or_partial", ["reboot", "uptime"])
def test_rejects_invented_and_partial_commands(tmp_path, invented_or_partial):
    decision = structured("REVIEW_COMMAND", commands=[invented_or_partial], risk="LOW")
    with client_with_answer(decision, []) as client:
        with pytest.raises(ClassificationError, match="not_verbatim"):
            ChatTaskClassifier(profile(tmp_path), client).classify(messages("```bash\nuptime\nfree -h\n```"))


@pytest.mark.parametrize(("command", "expected"), [
    ("ssh operator@nas uptime", "nas"),
    ("ssh operator@elsewhere uptime", None),
    ("ssh -p 22 operator@nas uptime", "nas"),
    ("ssh -o HostName=elsewhere operator@nas uptime", None),
])
def test_ssh_target_requires_an_unambiguous_configured_alias(tmp_path, command, expected):
    decision = structured("REVIEW_COMMAND", commands=[command], risk="LOW")
    with client_with_answer(decision, []) as client:
        result = ChatTaskClassifier(profile(tmp_path), client, allowed_hosts={"nas"}).classify(messages(
            f"```bash\n{command}\n```"))
    assert result.target == expected
    assert result.commands[0].shell == "ssh"
    assert result.commands[0].risk != "LOW"


@pytest.mark.parametrize(("action", "answer", "required"), [
    ("CONTINUE_REQUIRED", "Die Analyse steht. Als Nächstes können wir den Treiber testen.", None),
    ("USER_INPUT_REQUIRED", "Teste den Treiber auf deinem Rechner.", "Testergebnis mitteilen"),
])
def test_checkpoint_and_actual_input_are_distinct(tmp_path, action, answer, required):
    records = []
    with client_with_answer(structured(action, required_input=required), records) as client:
        decision = ChatTaskClassifier(profile(tmp_path), client).classify(messages(answer))
    assert (decision.action, decision.required_input) == (action, required)
    assert "Prefer USER_INPUT_REQUIRED" in json.loads(records[0].content)["messages"][0]["content"]


COLLECTOR_CHECKPOINT = (
    "Für die Raumauswahl verwende ich denselben Generationsmarker wie für die Zeitplansollwerte. "
    "Damit kann die Kaskade erkennen, ob Raumauswahl und Sollwerte aus einer abgeschlossenen "
    "Veröffentlichung stammen.\n\n"
    "Den alten, manuell beschreibbaren Datenpunkt einfach zusätzlich zu aktualisieren, wäre weniger sauber: "
    "Damit hätten wir weiterhin zwei konkurrierende Informationsquellen.\n\n"
    "Publisher und Kaskade sind auf dem neuen Entwicklungsbranch entsprechend angepasst.\n\n"
    "Der neue Datenpunkt lautet `Zeitplan.AktiverRaum`. Er wird vor der abschließenden Bestätigung der "
    "Zeitplangeneration geschrieben und geprüft. Die Kaskade verwendet bei aktiviertem Zeitplan nicht "
    "mehr die alte Raumauswahl.\n\n"
    "Der Regressionstest enthält jetzt absichtlich eine falsche alte Raumauswahl, damit genau der bei dir "
    "aufgetretene Fehler reproduziert wird.\n\n"
    "Offen ist noch die Anpassung des Laufzeit-Snapshot-Collectors, damit auch die Force-Statusanzeige den "
    "neuen Datenpunkt verwendet. Sonst wäre zwar die Regelung korrigiert, die Anzeige könnte aber weiterhin "
    "den alten Raum melden.\n\n"
    "Die Änderungen sind bisher nur auf dem Branch `fix/heating-active-room-20261130` vorhanden. "
    "Es wurde noch nichts produktiv installiert."
)


@pytest.mark.parametrize(("prior_request", "addendum", "auto", "observed", "expected_action", "expected_reply"), [
    ("Mach mit der Raumauswahl weiter.", "", True, True, "CONTINUE_REQUIRED", "Weiter"),
    ("Mach mit der Raumauswahl weiter.", "", False, True, "CONTINUE_REQUIRED", None),
    ("Mach mit der Raumauswahl weiter.", "", True, False, "CONTINUE_REQUIRED", None),
    ("Weiter", "", True, True, "CONTINUE_REQUIRED", None),
    ("Mach mit der Raumauswahl weiter.", "Bitte erteile dafür deine Freigabe.",
     True, True, "USER_INPUT_REQUIRED", None),
    ("Mach mit der Raumauswahl weiter.", "Installiere das Update zuerst auf deinem NAS.",
     True, True, "USER_INPUT_REQUIRED", None),
    ("Mach mit der Raumauswahl weiter.", "Die CI läuft noch.",
     True, True, "USER_INPUT_REQUIRED", None),
    ("Warte auf meine Freigabe.", "", True, True, "USER_INPUT_REQUIRED", None),
    ("Mach mit der Raumauswahl weiter.", "Der zu prüfende Befehl lautet `git status`.",
     True, True, "USER_INPUT_REQUIRED", None),
])
def test_development_checkpoint_corrects_invented_deployment_decision_through_outbox(
        tmp_path, prior_request, addendum, auto, observed, expected_action, expected_reply):
    answer_text = COLLECTOR_CHECKPOINT + ("\n\n" + addendum if addendum else "")
    store = ChatStore(tmp_path / "checkpoint.sqlite")
    turn = snapshot(reply=answer_text, observed=observed)
    turn.messages[0].text = prior_request
    turn.document_nonce = "1" * 36
    model = structured("USER_INPUT_REQUIRED", required_input="Prüfen oder Installieren des Updates",
                       required_input_kind="DECISION", suggested_next_step="Auf dem NAS installieren.")
    records = []
    with client_with_answer(model, records) as client:
        engine = ChatTaskEngine(store, ChatTaskClassifier(profile(tmp_path), client))
        try:
            store.outbox.set_auto("chat-123", auto)
            store.put(turn)
            engine.tick()
            message = store.messages(19)[-1]
            if not observed:
                assert engine.enqueue(19, manual=True)
            engine.jobs.join()
            task = engine.ledger.list()[0]
            assert task["action"] == expected_action
            assert len(records) == 1
            if expected_action == "CONTINUE_REQUIRED":
                assert task["required_input"] is None and task["required_input_kind"] is None
                assert task["suggested_next_step"] == "die Anpassung des Laufzeit-Snapshot-Collectors"
                assert store.outbox.suggested_reply(19, "chat-123", message["message_id"], message["sha256"]) == "Weiter"
            reply = store.outbox.ready_reply(19, "chat-123")
            assert (reply["text"] if reply else None) == expected_reply
            if reply:
                assert store.outbox.ready_reply(19, "chat-123") == reply
        finally:
            engine.shutdown()


def test_restart_ignores_history_and_selected_analysis_uses_only_its_prefix(tmp_path):
    store = ChatStore(tmp_path / "test.sqlite")
    old = snapshot(suffix="old", reply="Historisch")
    newer = snapshot(suffix="new", reply="Anderer Auftrag")
    store.put(newer.model_copy(update={"messages": old.messages + newer.messages}))
    records = []
    answer = structured("NO_ACTION")
    with client_with_answer(answer, records) as client:
        engine = ChatTaskEngine(store, ChatTaskClassifier(profile(tmp_path), client))
        try:
            engine.tick()
            assert not engine.ledger.list()
            user, previous = store.messages(19)[:2]
            for message, accepted in [(user, False), (previous, True)]:
                assert engine.enqueue(19, manual=True, conversation_id="chat-123",
                                      message_key=(message["message_id"], message["sha256"])) is accepted
            wait_for(lambda: engine.ledger.list()[0]["status"] == "DONE")
            context = json.loads(json.loads(records[0].content)["messages"][1]["content"])["conversation"]
            assert context[-1]["text"] == "Historisch"
            assert engine.ledger.list()[0]["message_id"] == "aold"
            store.remove(19)
            with store.connect() as db:
                assert db.execute("SELECT answer_text FROM chat_tasks").fetchone() == ("Historisch",)
        finally:
            engine.shutdown()
