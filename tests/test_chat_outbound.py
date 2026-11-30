"""Authenticated draft/claim/receipt tests with synthetic conversations."""
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from worker.chat_outbound import DraftClaim, DraftReceipt, OutboxError
from worker.chat_sync import ChatSnapshot, ChatStore, create_app
from worker.chat_task_classifier import TaskDecision
from worker.chat_tasks import ChatTaskEngine, TaskLedger, identity
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks

NONCE = "1" * 36
TOKEN = "b" * 64
ORIGIN = "chrome-extension://" + "a" * 32


def snapshot(nonce=NONCE, conversation="chat-a", *, generating=False, text="Antwort"):
    return ChatSnapshot(tab_id=17, conversation_id=conversation, title="Test-Chat",
                        generating=generating, document_nonce=nonce, messages=[
                            {"role": "assistant", "message_id": "a1", "text": text, "complete": True},
                        ])


def reply_snapshot(number=1, *, prompt="Bitte prüfe den Stand.", answer="Die Prüfung kann fortgesetzt werden.",
                   observed=True, conversation="chat-a", nonce=NONCE):
    return ChatSnapshot(
        tab_id=17, conversation_id=conversation, title="Test-Chat", generating=False, document_nonce=nonce,
        completed_message_id=f"a{number}" if observed else None,
        messages=[
            {"role": "user", "message_id": f"u{number}", "text": prompt, "complete": True},
            {"role": "assistant", "message_id": f"a{number}", "text": answer, "complete": True},
        ],
    )


class ContinueTask:
    def classify(self, _messages):
        return TaskDecision("CONTINUE_REQUIRED", "Fortsetzen", "Noch ein Schritt offen", "", False)


def test_chat_opt_in_applies_to_new_turns_only_and_can_be_revoked(tmp_path):
    store = ChatStore(tmp_path / "auto.sqlite")
    outbox = store.outbox
    engine = ChatTaskEngine(store, ContinueTask())

    def capture(turn):
        store.put(turn)
        engine.tick()
        engine.jobs.join()

    try:
        assert not outbox.auto_enabled("chat-a")
        capture(reply_snapshot())
        assert outbox.ready_reply(17, "chat-a") is None
        outbox.set_auto("chat-a", True)
        capture(reply_snapshot())
        assert outbox.ready_reply(17, "chat-a") is None
        assert not outbox.auto_enabled("chat-b")
        assert ChatStore(store.path).outbox.auto_enabled("chat-a")
        capture(reply_snapshot(2, prompt="Weiter"))
        assert outbox.ready_reply(17, "chat-a") is None
        capture(reply_snapshot(3, answer="Bitte lade ein Foto hoch."))
        assert outbox.ready_reply(17, "chat-a") is None
        capture(reply_snapshot(4))
        ready = outbox.ready_reply(17, "chat-a")
        assert ready["text"] == "Weiter"
        assert outbox.ready_reply(17, "chat-a") == ready
        assert outbox.ready_reply(17, "chat-b") is None
        outbox.set_auto("chat-a", False)
        assert outbox.ready_reply(17, "chat-a") is None
        assert not outbox.auto_enabled("chat-a")
        msg = store.messages(17)[-1]
        assert outbox.suggested_reply(17, "chat-a", msg["message_id"], msg["sha256"]) == "Weiter"
    finally:
        engine.shutdown()


@pytest.mark.parametrize("reload", [False, True])
def test_button_authorizes_one_immutable_reply_in_current_document(tmp_path, reload):
    store = ChatStore(tmp_path / "button.sqlite")
    snapshot = reply_snapshot(observed=False)
    store.put(snapshot)
    ledger = TaskLedger(store)
    msg = store.messages(17)[-1]
    assert ledger.begin(17, "chat-a", msg)
    ledger.update(identity("chat-a", msg), "DONE", ContinueTask().classify([]))
    address = (17, "chat-a", msg["message_id"], msg["sha256"])
    assert store.outbox.suggested_reply(*address) == "Weiter"
    store.outbox.send_suggestion(*address, "Weiter")
    with pytest.raises(OutboxError, match="suggestion_not_current"):
        store.outbox.send_suggestion(*address, "Weiter")
    with TestClient(create_app(store, TOKEN, "a" * 32)) as client:
        ready_path = "/v2/outbound/17/chat-a/ready"
        headers = {"Authorization": "Bearer " + TOKEN, "Origin": ORIGIN}
        assert client.post(ready_path).status_code == 401
        ready = client.post(ready_path, headers=headers).json()["reply"]
        assert ready["text"] == "Weiter"
        assert client.get("/v2/outbound/17/chat-a", headers=headers).json()["draft"] is None
        path = "/v2/outbound/" + ready["job_id"] + "/claim"
        claim = {"tab_id": 17, "conversation_id": "chat-a", "document_nonce": NONCE, "text": "Weiter",
                 "approved_reply": True}
        for override in ({"text": "beliebig"}, {"approved_reply": False}, {"conversation_id": "anderer"}):
            assert client.post(path, json={**claim, **override}, headers=headers).status_code == 409
        if reload:
            store.put(snapshot.model_copy(update={"document_nonce": "2" * 36}))
            assert client.post(path, json=claim, headers=headers).status_code == 409
            assert client.post(ready_path, headers=headers).json()["reply"] is None
        else:
            result = client.post(path, json=claim, headers=headers)
            assert result.status_code == 200 and result.json()["latest_only"]
            assert client.post(path, json=claim, headers=headers).status_code == 409
            assert client.post(ready_path, headers=headers).json()["reply"] is None


@pytest.mark.parametrize(("conclusion", "text"), [
    ("success", "grün"), ("failure", "rot"), ("cancelled", None), ("action_required", None),
])
def test_ci_reply_uses_only_verified_terminal_result_for_the_linked_run(tmp_path, conclusion, text):
    store = ChatStore(tmp_path / "ci.sqlite")
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    url = "https://github.com/acme/repo/actions/runs/123"
    engine = ChatTaskEngine(store, ContinueTask(), direct_task=links.enroll_requested)
    try:
        store.outbox.set_auto("chat-a", True)
        store.put(reply_snapshot(prompt=f"Überwache {url}", answer=f"Ich behaupte Erfolg: {url}"))
        engine.tick()
        msg = store.messages(17)[-1]
        address = (17, "chat-a", msg["message_id"], msg["sha256"])
        assert store.outbox.suggested_reply(*address) is None
        assert store.outbox.ready_reply(17, "chat-a") is None
        with store.connect() as db:
            update = db.execute("UPDATE watched_github_runs SET status='completed',conclusion=?,active=0 WHERE url=?",
                                (conclusion, url))
            assert update.rowcount == 1
        assert store.outbox.suggested_reply(*address) == text
        draft = store.outbox.ready_reply(17, "chat-a")
        if text is None:
            assert draft is None
        else:
            assert draft["text"] == text
            claim = DraftClaim(tab_id=17, conversation_id="chat-a", document_nonce=NONCE,
                               text=text, approved_reply=True)
            claimed = store.outbox.claim(draft["job_id"], claim)
            store.outbox.finish(draft["job_id"], DraftReceipt(
                claim_id=claimed["claim_id"], status="SENT", observed_message_id="ack"))
            store.put(reply_snapshot(2, prompt=f"Überwache {url}", answer=url))
            engine.tick()
            assert store.outbox.ready_reply(17, "chat-a") is None
    finally:
        engine.shutdown()


def test_delegated_ci_rerun_waits_for_the_new_attempt_then_auto_replies(tmp_path):
    store = ChatStore(tmp_path / "rerun.sqlite")
    url = "https://github.com/acme/repo/actions/runs/123"
    attempt = 2

    def github_api(_request):
        return httpx.Response(200, json={"id": 123, "html_url": url, "status": "completed",
                                         "conclusion": "failure" if attempt == 2 else "success",
                                         "run_attempt": attempt})
    with httpx.Client(transport=httpx.MockTransport(github_api)) as client:
        monitor = GitHubRunMonitor(store, client=client, start_thread=False)
        links = TaskRunLinks(store, monitor)
        engine = ChatTaskEngine(store, ContinueTask(), direct_task=links.enroll_requested)
        try:
            monitor.watch(url)
            monitor.poll_once()
            assert monitor.list(url)[0]["run_attempt"] == 2
            assert monitor.take_notification(url, "completed")
            store.outbox.set_auto("chat-a", True)
            turn = reply_snapshot(prompt="Kannst du den Test erneut starten und mich bitten diesen zu überwachen?",
                                  answer=f"Bitte überwache den folgenden CI-Workflow: {url}")
            store.put(turn)
            engine.tick()
            task, = engine.ledger.list()
            assert links.get(task["task_id"])["approved"]
            monitor.poll_once()
            assert monitor.list(url)[0]["status"] == "PENDING"
            assert store.outbox.ready_reply(17, "chat-a") is None
            attempt = 3
            with store.connect() as db:
                db.execute("UPDATE watched_github_runs SET next_check=0 WHERE url=?", (url,))
            monitor.poll_once()
            assert monitor.take_notification(url, "completed")
            ready = store.outbox.ready_reply(17, "chat-a")
            assert ready["text"] == "grün"
            with store.connect() as db:
                assert db.execute("SELECT reply_key FROM chat_outbound").fetchone()[0] == f"ci:{url}#3"
        finally:
            engine.shutdown()


@pytest.mark.parametrize(("error", "retry"), [
    ("send_unavailable", True), ("delivery_uncertain", False), ("confirmation_missing", False),
])
def test_manual_retry_only_when_browser_confirmed_it_did_not_click(tmp_path, error, retry):
    store = ChatStore(tmp_path / "retry.sqlite")
    store.put(reply_snapshot(observed=False))
    ledger = TaskLedger(store)
    msg = store.messages(17)[-1]
    assert ledger.begin(17, "chat-a", msg)
    ledger.update(identity("chat-a", msg), "DONE", ContinueTask().classify([]))
    address = (17, "chat-a", msg["message_id"], msg["sha256"])
    store.outbox.send_suggestion(*address, "Weiter")
    ready = store.outbox.ready_reply(17, "chat-a")
    claim = store.outbox.claim(ready["job_id"], DraftClaim(
        tab_id=17, conversation_id="chat-a", document_nonce=NONCE, text="Weiter", approved_reply=True))
    store.outbox.finish(ready["job_id"], DraftReceipt(claim_id=claim["claim_id"], status="FAILED", error=error))
    assert store.outbox.ready_reply(17, "chat-a") is None
    assert store.outbox.suggested_reply(*address) == ("Weiter" if retry else None)
    if retry:
        store.outbox.send_suggestion(*address, "Weiter")
        assert store.outbox.ready_reply(17, "chat-a")["job_id"] != ready["job_id"]


@pytest.fixture
def draft(tmp_path):
    store = ChatStore(tmp_path / "chats.sqlite")
    store.put(snapshot())
    sha = store.messages(17)[0]["sha256"]
    job = store.outbox.create(17, "chat-a", "a1", sha, "Manueller Probeentwurf")
    return store, job, sha


def test_authenticated_preview_grants_no_send_and_claim_is_one_use(draft):
    store, job, sha = draft
    receipt = {"claim_id": "1" * 32, "status": "SENT", "observed_message_id": "u2"}
    with TestClient(create_app(store, TOKEN, "a" * 32)) as client:
        route = "/v2/outbound/"
        heads = {"Authorization": f"Bearer {TOKEN}", "Origin": ORIGIN}
        assert client.get(route + "17/chat-a").status_code == 401
        assert client.get(route + "17/chat-b", headers=heads).json()["draft"] is None
        preview = client.get(route + "17/chat-a", headers=heads).json()["draft"]
        assert preview["job_id"] == job and preview["title"] == "Test-Chat"
        assert client.post(route + job + "/receipt", json=receipt, headers=heads).status_code == 409
        payload = {"tab_id": 17, "conversation_id": "chat-a", "document_nonce": NONCE,
                   "text": "Bearbeiteter Probeentwurf"}
        for override in ({"conversation_id": "chat-b"}, {"tab_id": 18}, {"document_nonce": "2" * 36},
                         {"text": TOKEN}, {"text": "Password: fake-test-secret"}):
            assert client.post(route + job + "/claim", headers=heads,
                               json={**payload, **override}).status_code == 409
        assert store.outbox.latest(17, "chat-a", "a1", sha)["status"] == "AWAITING_APPROVAL"
        result = client.post(route + job + "/claim", json=payload, headers=heads)
        assert result.status_code == 200 and result.json()["text"] == payload["text"]
        assert client.post(route + job + "/claim", json=payload, headers=heads).status_code == 409
        receipt["claim_id"] = result.json()["claim_id"]
        assert client.post(route + job + "/receipt", headers=heads,
                           json={**receipt, "observed_message_id": None}).status_code == 409
        assert client.post(route + job + "/receipt", json=receipt, headers=heads).status_code == 200
        assert client.post(route + job + "/receipt", json=receipt, headers=heads).status_code == 409
    assert ChatStore(store.path).outbox.latest(17, "chat-a", "a1", sha)["status"] == "SENT"


@pytest.mark.parametrize("change", [{"nonce": "2" * 36}, {"conversation": "other"},
                                    {"text": "Bearbeitete Antwort"}])
def test_reload_navigation_and_edits_invalidate_draft(draft, change):
    store, job, sha = draft
    store.put(snapshot(**change))
    with pytest.raises(OutboxError, match="draft_not_current"):
        store.outbox.claim(job, DraftClaim(tab_id=17, conversation_id="chat-a",
                                           document_nonce=NONCE, text="Prüftext"))
    assert store.outbox.latest(17, "chat-a", "a1", sha)["status"] == "FAILED"


def test_cancel_and_browser_failure_are_terminal(draft):
    store, job, sha = draft
    claim = DraftClaim(tab_id=17, conversation_id="chat-a", document_nonce=NONCE, text="Test")
    assert store.outbox.cancel(job)
    assert store.outbox.latest(17, "chat-a", "a1", sha)["status"] == "CANCELLED"
    with pytest.raises(OutboxError):
        store.outbox.claim(job, claim)
    job = store.outbox.create(17, "chat-a", "a1", sha, "Neuer Versuch")
    store.put(snapshot(generating=True))
    with pytest.raises(OutboxError, match="generation_active"):
        store.outbox.claim(job, claim)
    store.put(snapshot())
    claim_id = store.outbox.claim(job, claim)["claim_id"]
    assert store.outbox.finish(job, DraftReceipt(claim_id=claim_id, status="FAILED",
                                                error="composer_unavailable"))
    assert store.outbox.latest(17, "chat-a", "a1", sha)["status"] == "FAILED"


def test_concurrent_claims_admit_only_one_and_lost_receipt_is_not_replayed(draft):
    store, job, sha = draft
    claim = DraftClaim(tab_id=17, conversation_id="chat-a", document_nonce=NONCE, text="Test")

    def attempt():
        try:
            return store.outbox.claim(job, claim)
        except OutboxError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: attempt(), range(2)))
    assert len([result for result in results if result]) == 1
    with store.connect() as db:
        db.execute("UPDATE chat_outbound SET updated_at=0 WHERE job_id=?", (job,))
    reopened = ChatStore(store.path).outbox
    state = reopened.latest(17, "chat-a", "a1", sha)
    assert (state["status"], state["error"]) == ("FAILED", "delivery_uncertain")
    assert reopened.pending(17, "chat-a") is None
