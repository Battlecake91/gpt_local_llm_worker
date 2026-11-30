"""Workbench endpoints using local fixtures, without SSH or outbound traffic."""
import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from test_operator_hosts import fixture_key_and_fingerprint
from worker.chat_runtime import ChatRuntime
from worker.chat_sync import ChatMessage, ChatSnapshot, ChatStore
from worker.chat_task_classifier import ChatTaskClassifier, TaskDecision
from worker.chat_tasks import ChatTaskEngine, identity
from worker.chat_web import create_web_app
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.live_approval import LiveTargetBinding
from worker.ssh_protocol import parse_ssh_request

ORIGIN = "http://127.0.0.1:8766"
API = "/workbench/api"
DETAIL = API + "/chats/5/test-chat"
RUN = "https://github.com/acme/worker/actions/runs/123"


@pytest.fixture
def worker(tmp_path):
    with httpx.Client(transport=httpx.MockTransport(
            lambda req: pytest.fail(f"Unexpected request {req.method} {req.url}"))) as network:
        store = ChatStore(tmp_path / "chat.sqlite")
        monitor = GitHubRunMonitor(store, client=network, start_thread=False)
        tasks = ChatTaskEngine(store, ChatTaskClassifier(tmp_path / "profiles.json", network))
        links = TaskRunLinks(store, monitor)
        key, _ = fixture_key_and_fingerprint()
        targets = {"lab": LiveTargetBinding("lab", "lab.example.invalid", 2222, "operator", key)}
        runtime = ChatRuntime(store, tasks, monitor, links, "a" * 32, "b" * 64, targets)
        app, url = create_web_app(runtime, 8766)
        # Without TestClient's lifespan, cases can call runtime.tick() deterministically.
        client = TestClient(app, base_url=ORIGIN)
        try:
            yield runtime, client, {"Authorization": "Bearer " + url.split("#")[1]}
        finally:
            client.close()
            runtime.close()


def snapshot(store, text, *, conversation_id="test-chat", generating=False, complete=True):
    store.put(ChatSnapshot(
        tab_id=5, conversation_id=conversation_id, title="NAS-Prüfung", generating=generating,
        messages=[ChatMessage(role="assistant", message_id="answer-1", text=text, complete=complete)],
    ))
    return store.messages(5)[0]


def test_workbench_scope_host_and_origin(worker):
    runtime, client, headers = worker
    page = client.get("/workbench/")
    assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["Cache-Control"] == "no-store"
    assert client.get(API + "/overview").status_code == 401
    assert client.get(API + "/overview", headers={"Authorization": "Bearer " + runtime.bridge_token}).status_code == 401
    assert client.get("/v2/health", headers=headers).status_code == 401
    extension_headers = {"Authorization": "Bearer " + runtime.bridge_token,
                         "Origin": "chrome-extension://" + runtime.extension_id}
    assert client.get("/v2/health", headers=extension_headers).status_code == 200
    assert client.get("/v2/health", headers={**extension_headers, "Origin": ORIGIN}).status_code == 403
    for rejected in ({"Host": "rebound.example:8766"}, {"Origin": "https://malicious.example"},
                     {"Sec-Fetch-Site": "cross-site"}, {"Origin": extension_headers["Origin"]}):
        assert client.get(API + "/overview", headers={**headers, **rejected}).status_code == 403
    assert client.get(API + "/overview", headers={**headers, "Origin": ORIGIN}).json()["chats"] == []


def test_preview_preserves_batch_digest_and_risk_without_execution(worker):
    runtime, client, headers = worker
    batch = {"schema_version": 1, "kind": "ssh_batch", "request_id": "preview-1",
             "target": "lab", "working_directory": "/srv", "description": "Fixture",
             "commands": [{"id": name, "command": command, "timeout_seconds": 5}
                          for name, command in (("read", "uptime"), ("change", "systemctl restart demo"),
                                                ("privileged", "sudo -n true"), ("other", "custom-tool"))]}
    text = json.dumps(batch)
    message = snapshot(runtime.store, text)
    detail = client.get(DETAIL, headers=headers).json()["ssh"]
    assert [row["risk"] for row in detail["commands"]] == ["LOW", "MEDIUM", "HIGH", "UNKNOWN"]
    assert [row["text"] for row in detail["commands"]] == [row["command"] for row in batch["commands"]]
    assert detail["answer_sha256"] == message["sha256"]
    assert detail["batch_sha256"] == parse_ssh_request(text, {"lab"}).command_sha256
    assert detail["fingerprint"] == fixture_key_and_fingerprint()[1]
    assert client.post(API + "/ssh/execute", headers=headers, json=batch).status_code == 404
    assert client.post(DETAIL + "/action", headers=headers, json={
        "kind": "execute", "message_id": message["message_id"], "sha256": message["sha256"],
    }).status_code == 422
    with runtime.store.connect() as db:
        assert db.execute("SELECT count(*) FROM chat_outbound").fetchone()[0] == 0
        assert not db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'live_%'").fetchall()

    snapshot(runtime.store, json.dumps({**batch, "target": "unknown"}))
    assert client.get(DETAIL, headers=headers).json()["ssh"] == {"error": "host_not_allowlisted"}
    snapshot(runtime.store, "Ein normales Shell-Beispiel\n\n    uptime")
    assert client.get(DETAIL, headers=headers).json()["ssh"] is None
    snapshot(runtime.store, text, generating=True, complete=False)
    assert client.get(DETAIL, headers=headers).json()["ssh"] is None
    runtime.targets["lab"] = replace(runtime.targets["lab"], host_public_key="ssh-ed25519 invalid")
    snapshot(runtime.store, text)
    assert client.get(DETAIL, headers=headers).json()["ssh"] == {"error": "invalid_host_key"}


def test_ci_approval_requires_displayed_run_and_current_answer(worker):
    runtime, client, headers = worker
    answer = snapshot(runtime.store, "Der CI-Run ist hier: " + RUN)
    task_id = identity("test-chat", answer)
    runtime.tasks.ledger.begin(5, "test-chat", answer)
    runtime.tasks.ledger.update(task_id, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "Workflow", "CI läuft", "fixture", False, RUN))
    runtime.tick()
    view = client.get(DETAIL, headers=headers).json()["view"]
    assert view["can_approve"] and view["url"] == RUN
    action = {"kind": "watch_ci", "message_id": answer["message_id"], "sha256": answer["sha256"], "url": RUN}
    assert client.post(DETAIL + "/action", headers=headers, json={**action, "url": RUN + "4"}).status_code == 409
    snapshot(runtime.store, "Aktualisierte Antwort")
    assert client.post(DETAIL + "/action", headers=headers, json=action).status_code == 409
    snapshot(runtime.store, answer["text"], generating=True)
    assert client.post(DETAIL + "/action", headers=headers, json=action).status_code == 409
    snapshot(runtime.store, answer["text"])
    assert client.post(DETAIL + "/action", headers=headers, json=action).status_code == 200
    assert client.post(DETAIL + "/action", headers=headers, json=action).status_code == 200
    assert len(runtime.monitor.list()) == 1
    snapshot(runtime.store, answer["text"], conversation_id="other-chat")
    assert client.post(DETAIL + "/action", headers=headers, json=action).status_code == 404
