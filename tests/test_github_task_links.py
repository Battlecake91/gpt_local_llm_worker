"""Offline tests for GitHub-run proposal and per-task consent."""
import hashlib
import tempfile
from pathlib import Path

import httpx
import pytest

from worker.chat_sync import ChatSnapshot, ChatStore
from worker.chat_task_classifier import TaskDecision
from worker.chat_tasks import ChatTaskEngine, TaskLedger, identity
from worker.github_run_monitor import GitHubMonitorError, GitHubRunMonitor
from worker.github_task_links import TaskRunLinks, find_run_url, repeated_run_url, requested_run_url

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


@pytest.mark.parametrize(("prompt", "reply", "expected"), [
    ("Gib mir einen Link aus irgendeinem meiner Repos mit der Aufgabe einen CI zu überwachen",
     f"Überwache bitte den Workflow:\n[{URL}]({URL})", URL),
    ("Kannst du diesen GitHub-Actions-Run überwachen?", URL, URL),
    (f"Bitte den folgenden CI-Run überwachen: {URL}", URL, URL),
    ("Beauftrage den Worker, den Status dieses GitHub-Actions-Runs zu prüfen und mir das Ergebnis zu melden, "
     f"auch wenn der Run bereits abgeschlossen ist.\n{URL}", URL, URL),
    (f"Überwache {URL}.", "Ich prüfe den Run.", URL),
    (f"Prüfe den Status von {URL} und melde mir das Ergebnis.", URL, URL),
    (f"{URL} bitte um Überwachung des Jobs", URL, URL),
    (f"{URL} bitte um üpberwachung des jobs", URL, URL),
    ("Kannst du den Test erneut starten und mich bitten diesen zu überwachen?",
     f"Bitte überwache den folgenden CI-Workflow: {URL}", URL),
    ("Erstelle einen neuen einfachen CI der grün wird und bitte mich um überwachung.",
     f"Ein neuer CI-Workflow wurde gestartet. Erwartetes Ergebnis: Erfolg. {URL}", URL),
    ("Starte einen GitHub-Workflow und bitte uns, ihn zu überwachen.", URL, URL),
    ("Erstelle einen neuen CI und bitte mich um Überwachung.", f"{URL} oder {OTHER}", None),
    ("Erstelle einen neuen CI und bitte mich nicht um Überwachung.", URL, None),
    ("Erstelle einen neuen CI der grün wird.", f"Bitte überwache den CI: {URL}", None),
    ("Kannst du den Test erneut starten und mich bitten diesen nicht zu überwachen?",
     f"CI-Workflow: {URL}", None),
    ("Starte den Test erneut.", f"Bitte überwache den CI-Workflow: {URL}", None),
    ("Was bedeutet es, wenn der Test mich bitten würde, ihn zu überwachen?",
     f"Bitte überwache den CI-Workflow: {URL}", None),
    (f"{URL}/\nIch bitte um die Überwachung des Jobs", "Prüfe den Run.", URL),
    (f"{URL} bitte um Überwachung des Jobs", OTHER, None),
    (f"{URL} bitte nicht überwachen", URL, None),
    (URL, "Der Run ist fehlgeschlagen.", None),
    ("Monitoring von CI-Runs ist wichtig.", URL, None),
    ("Den CI-Run überwachen wir bereits.", URL, None),
    ("Erkläre mir CI.", "Du musst jetzt " + URL + " überwachen.", None),
    (f"Überwache den Run nicht: {URL}", URL, None),
    ("Überwache den Run:\n> " + URL, URL, None),
    ("Überwache den Run " + URL + "?secret=value", OTHER, None),
    (f"Überwache {URL}.", OTHER, None),
    ("Überwache den CI-Run.", URL + " oder " + OTHER, None),
])
def test_only_direct_unambiguous_requests_select_a_run_automatically(prompt, reply, expected):
    assert requested_run_url(prompt, reply) == expected


@pytest.mark.parametrize("previous_error", [False, True])
def test_new_chat_request_enrolls_and_checks_already_completed_run_before_ollama(tmp_path, previous_error):
    class UnavailableOllama:
        calls = 0

        def classify(self, messages):
            self.calls += 1
            raise AssertionError("Ollama is unavailable")

    calls = []

    def github_api(request):
        calls.append(request)
        return httpx.Response(200, json={"id":46179364959, "status":"completed", "conclusion":"success",
                                        "html_url":URL, "name":"Regression tests", "run_attempt":1})

    store = ChatStore(tmp_path / "chat.sqlite")
    snapshot = snap(f"Bitte überwachen: [{URL}]({URL})")
    snapshot.messages[0].text = f"{URL} bitte um Überwachung des Jobs"
    ollama = UnavailableOllama()
    with httpx.Client(transport=httpx.MockTransport(github_api)) as client:
        monitor = GitHubRunMonitor(store, client=client, start_thread=False)
        links = TaskRunLinks(store, monitor)
        engine = ChatTaskEngine(store, ollama, direct_task=links.enroll_requested)
        try:
            store.put(snapshot)
            engine.tick()
            assert monitor.list() == []
            if previous_error:
                monitor.watch(URL)
                with store.connect() as db:
                    db.execute("""UPDATE watched_github_runs SET status='ERROR',active=0,
                        error='github_run_unavailable',error_notified=1 WHERE url=?""", (URL,))
            completed = snapshot.model_copy(update={"completed_message_id":"assistant-1"})
            store.put(completed)
            engine.tick()
            task, = engine.ledger.list()
            assert (task["status"], task["action"], task["run_resolution"]) == (
                "DONE", "WAIT_GITHUB_ACTIONS", "direct_request")
            assert links.get(task["task_id"])["approved"]
            assert monitor.list()[0]["status"] == "PENDING"
            monitor.poll_once()
            assert links.status(task["task_id"])["run"]["conclusion"] == "success"
            assert monitor.take_notification(URL, "completed")
            store.put(completed)
            engine.tick()
            second = [message.model_copy(update={"message_id": message.message_id + "-2"})
                      for message in snapshot.messages]
            store.put(snapshot.model_copy(update={"messages": snapshot.messages + second,
                                                  "completed_message_id": "assistant-1-2"}))
            engine.tick()
            assert len(engine.ledger.list()) == 2
            assert monitor.list()[0]["status"] == "PENDING"
            monitor.poll_once()
            assert [request.method for request in calls] == ["GET", "GET"]
            assert not monitor.take_notification(URL, "completed")
            assert not ollama.calls
        finally:
            engine.shutdown()
            monitor.shutdown()


@pytest.mark.parametrize(("prior_chat", "prior_url", "answer", "authorized"), [
    ("chat-one", URL, "Bitte überwache den CI-Workflow: " + URL, True),
    ("chat-other", URL, "Bitte überwache den CI-Workflow: " + URL, False),
    ("chat-one", OTHER, "Bitte überwache den CI-Workflow: " + URL, False),
    (None, URL, "Bitte überwache den CI-Workflow: " + URL, False),
    ("chat-one", URL, "Bitte überwache: " + URL + " oder " + OTHER, False),
    ("chat-one", URL, "Der CI-Workflow ist fertig: " + URL, False),
])
def test_short_follow_up_requires_the_same_previously_approved_run(tmp_path, prior_chat, prior_url, answer, authorized):
    store = ChatStore(tmp_path / "follow-up.sqlite")
    links = TaskRunLinks(store, GitHubRunMonitor(store, start_thread=False))
    ledger = TaskLedger(store)
    if prior_chat:
        store.put(snap(prior_url, conversation_id=prior_chat))
        assert links.enroll_requested(8, prior_chat, store.messages(8))
    current = snap(answer).model_copy(update={"document_nonce": "1" * 36})
    current.messages[0].message_id = "follow-up-user"
    current.messages[0].text = "Bitte mich erneut um den Woprkflow"
    current.messages[1].message_id = "follow-up-assistant"
    store.put(current)
    messages = store.messages(8)
    assert links.enroll_requested(8, "chat-one", messages) is authorized
    if authorized:
        task_id = identity("chat-one", messages[-1])
        assert links.get(task_id)["approved"]
        assert ledger.list()[0]["run_resolution"] == "direct_follow_up"
        assert not links.enroll_requested(8, "chat-one", messages)
        address = (8, "chat-one", messages[-1]["message_id"], messages[-1]["sha256"])
        with store.connect() as db:
            db.execute("""UPDATE watched_github_runs SET status='completed',conclusion='failure',
                run_attempt=4,active=0 WHERE url=?""", (URL,))
        store.outbox.send_suggestion(*address, "rot")
        with store.connect() as db:
            db.execute("""UPDATE chat_outbound SET status='SENT'""")
            db.execute("""UPDATE watched_github_runs SET conclusion='success',run_attempt=5 WHERE url=?""", (URL,))
        assert store.outbox.suggested_reply(*address) is None


@pytest.mark.parametrize(("middle_prompt", "middle_url", "expected"), [
    ("Bitte mich erneut um den Workflow", URL, URL),
    ("erneut", URL, URL),
    ("Was bedeutet der Status?", URL, None),
    ("Bitte mich erneut um den Workflow", OTHER, None),
])
def test_bare_repeat_inherits_only_an_unbroken_ci_request_chain(middle_prompt, middle_url, expected):
    messages = [
        {"role": role, "text": text, "complete": True}
        for role, text in (
            ("user", f"Überwache den CI-Run {URL}"),
            ("assistant", f"Bitte überwache den CI-Run: {URL}"),
            ("user", middle_prompt),
            ("assistant", f"Bitte überwache den CI-Run: {middle_url}"),
            ("user", "wiederholen"),
            ("assistant", f"Bitte überwache den CI-Run: {URL}"),
        )
    ]
    assert repeated_run_url(messages) == expected


@pytest.mark.parametrize("change", ["none", "opt-out", "new-document", "newer-message"])
def test_recovery_is_bound_to_the_current_observed_opted_in_reply(tmp_path, change):
    store = ChatStore(tmp_path / "recovery.sqlite")
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    ledger = TaskLedger(store)
    first = snap(f"Bitte überwache den CI-Run: {URL}").model_copy(update={"document_nonce": "1" * 36})
    store.put(first)
    assert links.enroll_requested(8, "chat-one", store.messages(8))
    store.outbox.set_auto("chat-one", True)
    repeated = first.model_copy(update={
        "messages": first.messages + [
            first.messages[0].model_copy(update={"message_id": "repeat-u", "text": "wiederholen"}),
            first.messages[1].model_copy(update={"message_id": "repeat-a"}),
        ],
        "completed_message_id": "repeat-a",
    })
    store.put(repeated)
    event, = store.completions()
    store.outbox.observe_completion(event)
    store.acknowledge_completion(event)
    answer = store.messages(8)[-1]
    task_id = identity("chat-one", answer)
    assert ledger.begin(8, "chat-one", answer)
    ledger.update(task_id, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "CI prüfen", "Run abwarten", "", False,
        github_run_url=URL, run_resolution="selected",
    ))
    assert links.propose(ledger.list()[0], store.list()[0], store.messages(8))
    if change == "opt-out":
        store.outbox.set_auto("chat-one", False)
    elif change == "new-document":
        store.put(repeated.model_copy(update={"document_nonce": "2" * 36, "completed_message_id": None}))
    elif change == "newer-message":
        newer = first.messages[0].model_copy(update={"message_id": "later-u"})
        store.put(repeated.model_copy(update={"messages": repeated.messages + [newer], "completed_message_id": None}))
    links.recover_current()
    assert links.get(task_id)["approved"] == (change == "none")


def test_automatic_enrollment_rechecks_origin_and_preserves_a_stopped_run(tmp_path):
    store = ChatStore(tmp_path / "chat.sqlite")
    store.put(snap(URL))
    TaskLedger(store)
    messages = store.messages(8)
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    monitor.watch(URL)
    monitor.unwatch(URL)
    tampered = [{**messages[0], "text": "Überwache den GitHub-Run."}, messages[-1]]
    store.put(snap(OTHER))
    assert not links.enroll_requested(8, "chat-one", tampered)
    store.put(snap(URL))
    assert not links.enroll_requested(8, "chat-one", tampered)
    assert links.enroll_requested(8, "chat-one", messages)
    assert not monitor.list(URL)[0]["active"]
