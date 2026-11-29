"""Authenticated draft/claim/receipt tests with synthetic conversations."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from worker.chat_outbound import DraftClaim, DraftReceipt, OutboxError
from worker.chat_sync import ChatSnapshot, ChatStore, create_app

NONCE = "1" * 36
TOKEN = "b" * 64
ORIGIN = "chrome-extension://" + "a" * 32


def snapshot(nonce=NONCE, conversation="chat-a", *, generating=False, text="Antwort"):
    return ChatSnapshot(tab_id=17, conversation_id=conversation, title="Test-Chat",
                        generating=generating, document_nonce=nonce, messages=[
                            {"role": "assistant", "message_id": "a1", "text": text, "complete": True},
                        ])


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
