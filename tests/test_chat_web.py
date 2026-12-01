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
from worker.ssh_chat_diagnostics import ChatDiagnostics
from worker.ssh_rehearsal import SSHRehearsal, TEST_TARGET
from worker.ssh_transport import SSHHostConfig, SSHRunResult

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


def snapshot(store, text, *, conversation_id="test-chat", generating=False, complete=True, document_nonce=None):
    store.put(ChatSnapshot(
        tab_id=5, conversation_id=conversation_id, title="NAS-Prüfung", generating=generating,
        document_nonce=document_nonce,
        messages=[ChatMessage(role="assistant", message_id="answer-1", text=text, complete=complete)],
    ))
    return store.messages(5)[0]


def test_confirmed_ssh_result_becomes_manually_reviewable_draft(worker, tmp_path):
    runtime, client, headers = worker
    identity_file = tmp_path / "identity"
    identity_file.touch()
    key, _ = fixture_key_and_fingerprint()
    calls = []

    class Runner:
        def run(self, argv, timeout, limit, *, stdin_data):
            calls.append(argv)
            assert stdin_data == b"test-password\n" and timeout == 30 and limit == 6200
            assert "test-password" not in repr(argv)
            return SSHRunResult(0, "pool: storage\r\nstate: ONLINE\n", "test-password\n", False, False)

    runtime.diagnostics = ChatDiagnostics({
        "backup-nas": SSHHostConfig("backup-nas", "backup.example.test", "operator", 22, identity_file, key),
    }, Runner())
    text = '```bash\nssh -t operator@nas "sudo zpool status"\n```'
    answer = snapshot(runtime.store, text, document_nonce="1" * 36)
    detail = client.get(DETAIL, headers=headers).json()
    [command] = detail["diagnostic_commands"]
    assert command["source"] == 'ssh -t operator@nas "sudo zpool status"'
    assert [(row["alias"], bool(row["destination"])) for row in detail["diagnostic_targets"]] == [
        ("nas", False), ("backup-nas", True), ("vserver", False)]
    origin = {"message_id": answer["message_id"], "sha256": answer["sha256"]}
    action = {**origin, "target": "backup-nas", "command_id": command["id"],
              "confirmation": "2" * 36, "password": "test-password"}
    endpoint = DETAIL + "/ssh-diagnostic"
    assert client.post(endpoint, json=action).status_code == 401
    bad = client.post(endpoint, headers=headers, json={**action, "target": "invalid"})
    assert bad.status_code == 422 and "test-password" not in bad.text
    assert client.post(endpoint, headers=headers, json={**action, "target": "nas"}).status_code == 404
    assert client.post(endpoint, headers=headers, json={**action, "command_id": "0" * 64}).status_code == 409
    assert calls == []
    result = client.post(endpoint, headers=headers, json=action)
    assert result.status_code == 200
    assert calls[0][-2:] == ["operator@backup.example.test", "cd -- / && sudo -k -S -p '' -- zpool status"]
    assert client.post(endpoint, headers=headers, json=action).status_code == 409
    assert len(calls) == 1
    output = result.json()["text"]
    assert "state: ONLINE" in output and "test-password" not in output
    assert runtime.store.outbox.pending(5, "test-chat") is None
    assert client.post(DETAIL + "/draft", headers=headers, json={**origin, "text": output}).status_code == 200
    assert runtime.store.outbox.pending(5, "test-chat")["text"] == output
    assert client.get(DETAIL, headers=headers).json()["draft_status"] == "AWAITING_APPROVAL"
    snapshot(runtime.store, "```bash\nzpool status -c ./script\n```", document_nonce="1" * 36)
    assert client.get(DETAIL, headers=headers).json()["diagnostic_commands"] == []
    assert client.post(endpoint, headers=headers, json={**action, "confirmation": "3" * 36}).status_code == 409
    assert len(calls) == 1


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


def test_workbench_fixed_reply_validates_origin_and_never_queues_arbitrary_text(worker):
    runtime, client, headers = worker
    store = runtime.store
    store.put(ChatSnapshot(
        tab_id=5, conversation_id="test-chat", title="Fortsetzung", generating=False, document_nonce="1" * 36,
        messages=[ChatMessage(role="user", message_id="prompt", text="Wie geht es weiter?", complete=True),
                  ChatMessage(role="assistant", message_id="answer-1", text="Noch ein Schritt offen.", complete=True)],
    ))
    message = store.messages(5)[-1]
    key = identity("test-chat", message)
    runtime.tasks.ledger.begin(5, "test-chat", message)
    runtime.tasks.ledger.update(key, "DONE", TaskDecision("CONTINUE_REQUIRED", "Fortsetzen", "Fixture", "", False))
    origin = {"kind": "send_reply", "message_id": message["message_id"], "sha256": message["sha256"]}
    assert client.post(DETAIL + "/auto-reply", json={"enabled": True}).status_code == 401
    assert client.post(DETAIL + "/auto-reply", headers=headers, json={"enabled": "true"}).status_code == 422
    assert client.post(DETAIL + "/auto-reply", headers=headers, json={"enabled": True}).status_code == 200
    assert client.get(DETAIL, headers=headers).json()["auto_reply"] is True
    assert client.get(DETAIL, headers=headers).json()["reply_suggestion"] == "Weiter"
    assert client.post(DETAIL + "/action", headers=headers, json={**origin, "text": "beliebig"}).status_code == 422
    assert client.post(DETAIL + "/action", headers=headers, json={**origin, "text": "rot"}).status_code == 409
    assert client.post(DETAIL + "/action", headers=headers,
                       json={**origin, "text": "Weiter", "sha256": "0" * 64}).status_code == 409
    assert client.post(DETAIL + "/action", headers=headers, json={**origin, "text": "Weiter"}).status_code == 200
    assert client.post(DETAIL + "/action", headers=headers, json={**origin, "text": "Weiter"}).status_code == 409
    history = client.get(API + "/overview", headers=headers).json()
    assert len(history["reply_history"]) == 1
    assert history["reply_history"][0]["status"] == "READY"
    assert history["pending"] == []
    assert [row["task_id"] for row in history["archived"]] == [key]
    assert client.post(API + "/pending/ack", headers=headers, json={"task_ids": [key]}).status_code == 200
    assert client.get(API + "/overview", headers=headers).json()["archived"] == []


def test_ssh_test_is_opt_in_bound_to_origin_and_reuses_one_offline_result(worker, tmp_path):
    runtime, client, headers = worker
    store = runtime.store
    body = {"schema_version": 1, "kind": "ssh_batch", "request_id": "probe-1",
            "target": "ssh-test", "working_directory": "/tmp", "description": "Fixture",
            "commands": [{"id": name, "command": command, "timeout_seconds": 5}
                         for name, command in (("read", "uptime"), ("disk", "df -h"), ("mem", "free -h"),
                                               ("zfs", "zfs list"))]}
    text = json.dumps(body)
    message = snapshot(store, text)
    action = {"message_id": message["message_id"], "sha256": message["sha256"],
              "batch_sha256": parse_ssh_request(text, {"ssh-test"}).command_sha256}
    endpoint = DETAIL + "/ssh-test"
    assert client.post(endpoint, headers=headers, json=action).status_code == 404
    assert client.get(API + "/overview", headers=headers).json()["ssh_test_prompt"] is None

    path = tmp_path / "ssh-test.sqlite3"
    runtime.ssh_test = SSHRehearsal(path)
    runtime.targets["ssh-test"] = TEST_TARGET
    assert "ssh-test" in client.get(API + "/overview", headers=headers).json()["ssh_test_prompt"]
    detail = client.get(DETAIL, headers=headers).json()
    assert detail["view"]["headline"] == "SSH-Testauftrag"
    assert detail["ssh"]["test"] == {"supported": True, "status": None, "result": None}
    assert client.post(endpoint, json=action).status_code == 401
    assert client.post(endpoint, headers={**headers, "Origin": "https://other.invalid"}, json=action).status_code == 403
    assert client.post(endpoint, headers=headers, json={**action, "batch_sha256": "0" * 64}).status_code == 409
    assert client.post(endpoint, headers=headers, json={**action, "command": "uptime"}).status_code == 422
    results = client.post(endpoint, headers=headers, json=action)
    assert results.status_code == 200
    assert results.json()["mode"] == "MOCK_ONLY"
    assert [row["exit_code"] for row in results.json()["commands"]] == [0, 0, 0, 0]
    assert "mock/data" in results.json()["commands"][-1]["stdout"]
    assert client.post(endpoint, headers=headers, json=action).json() == results.json()
    runtime.ssh_test = SSHRehearsal(path)
    assert client.get(DETAIL, headers=headers).json()["ssh"]["test"]["result"] == results.json()
    assert runtime.ssh_test.store.recent_mock_results()[0]["conversation_id"] == "test-chat"
    assert len(runtime.ssh_test.store.recent_mock_results()) == 1

    bad = {**body, "commands": [{"id": "read", "command": "uptime && df -h", "timeout_seconds": 5}]}
    changed = snapshot(store, json.dumps(bad))
    assert client.post(endpoint, headers=headers, json=action).status_code == 409
    preview = client.get(DETAIL, headers=headers).json()["ssh"]
    assert preview["test"]["supported"] is False
    mismatch = {**action, "sha256": changed["sha256"], "batch_sha256": preview["batch_sha256"]}
    assert client.post(endpoint, headers=headers, json=mismatch).status_code == 409

    actual = snapshot(store, json.dumps({**body, "target": "lab"}))
    actual_preview = client.get(DETAIL, headers=headers).json()["ssh"]
    assert "test" not in actual_preview
    assert client.post(endpoint, headers=headers, json={**action, "sha256": actual["sha256"],
                       "batch_sha256": actual_preview["batch_sha256"]}).status_code == 409
    assert store.outbox.fixed_reply_history() == []


def test_plain_zfs_from_latest_answer_gets_read_only_preview_before_analysis(worker, tmp_path):
    runtime, client, headers = worker
    runtime.ssh_test = SSHRehearsal(tmp_path / "ssh-test.sqlite3")
    command = 'ssh -t operator@nas "sudo zfs list -t all -o name,used,avail -s name"'
    text = "So kannst du den Bestand auslesen.\n\n```bash\n" + command + "\n```"
    message = snapshot(runtime.store, text)
    detail = client.get(DETAIL, headers=headers).json()
    assert detail["task"] is None
    assert detail["view"]["headline"] == "ZFS-Befehl zur Prüfung"
    assert detail["ssh"] == {"advisory": True, "commands": [{
        "text": command, "risk": "MEDIUM", "reason": "Lesende ZFS-Abfrage mit angeforderten erhöhten Rechten.",
    }]}
    response = client.post(DETAIL + "/ssh-test", headers=headers, json={
        "message_id": message["message_id"], "sha256": message["sha256"], "batch_sha256": "0" * 64,
    })
    assert response.status_code == 409
    assert runtime.ssh_test.store.recent_mock_results() == []

    snapshot(runtime.store, text, generating=True)
    assert client.get(DETAIL, headers=headers).json()["ssh"] is None
    snapshot(runtime.store, "```bash\nsudo zfs list > output\n```")
    assert client.get(DETAIL, headers=headers).json()["ssh"] is None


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
