"""Use the packaged workbench in isolated Chromium against the real loopback API."""
import base64
import json
import socket
import threading

import httpx
import pytest
import uvicorn

from test_active_chat import until
from worker.chat_runtime import ChatRuntime
from worker.chat_sync import ChatMessage, ChatSnapshot, ChatStore
from worker.chat_task_classifier import ChatTaskClassifier, TaskDecision
from worker.chat_tasks import ChatTaskEngine, identity
from worker.chat_web import create_web_app
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.live_approval import LiveTargetBinding

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.acceptance
RUN = "https://github.com/acme/worker/actions/runs/123"


def seed(runtime, tab_id, cid, title, text, decision):
    runtime.store.put(ChatSnapshot(
        tab_id=tab_id, conversation_id=cid, title=title, generating=False,
        messages=[ChatMessage(role="assistant", message_id="answer-1", text=text, complete=True)],
    ))
    message = runtime.store.messages(tab_id)[0]
    runtime.tasks.ledger.begin(tab_id, cid, message)
    runtime.tasks.ledger.update(identity(cid, message), "DONE", decision)


def test_workbench_overview_chat_and_ci_in_chromium(tmp_path):
    def github(request):
        assert request.method == "GET"
        assert request.url.path == "/repos/acme/worker/actions/runs/123"
        return httpx.Response(200, json={"id": 123, "html_url": RUN, "name": "Worker CI",
                                         "status": "completed", "conclusion": "success"})

    store = ChatStore(tmp_path / "web.sqlite")
    with (socket.socket() as listener,
          httpx.Client(transport=httpx.MockTransport(github)) as network,
          playwright.sync_playwright() as browser):
        monitor = GitHubRunMonitor(store, client=network, start_thread=False)
        tasks = ChatTaskEngine(store, ChatTaskClassifier(tmp_path / "profiles.json", network))
        public_key = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode("ascii")
        target = LiveTargetBinding("lab", "lab.example.invalid", 22, "operator", "ssh-ed25519 " + public_key)
        runtime = ChatRuntime(store, tasks, monitor, TaskRunLinks(store, monitor), "a" * 32, "b" * 64,
                              {target.host_id: target})
        seed(runtime, 5, "receipt", "Hardware-Abnahme", "<img src=x onerror=alert(1)>",
             TaskDecision("USER_INPUT_REQUIRED", "Typenschild fehlt", "Foto fehlt", "fixture", False,
                          required_input="Foto vom Typenschild hochladen", required_input_kind="FILE_UPLOAD"))
        seed(runtime, 6, "ci", "Integration", "Der Workflow läuft. " + RUN,
             TaskDecision("WAIT_GITHUB_ACTIONS", "Worker CI", "GitHub-Run prüfen", "fixture", False, RUN))
        seed(runtime, 7, "lab", "SSH-Testsystem", json.dumps({
            "schema_version": 1, "kind": "ssh_batch", "request_id": "lab-check", "target": "lab",
            "working_directory": "/srv/lab", "description": "Synthetische Prüfung",
            "commands": [{"id": "read", "command": "uptime", "timeout_seconds": 4}],
        }), TaskDecision("NO_ACTION", "Analyse fertig", "", "fixture", False))
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        app, url = create_web_app(runtime, port)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until(lambda: server.started, "Workbench-API gestartet")
            chromium = browser.chromium.launch(
                channel="chromium", headless=True,
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                      "--no-proxy-server", "--disable-background-networking"],
            )
            try:
                page = chromium.new_page(viewport={"width": 390, "height": 844})
                console_errors = []
                page.on("pageerror", lambda error: console_errors.append(str(error)))
                page.goto(url)
                expect = playwright.expect
                expect(page.get_by_text("Lokal verbunden")).to_be_visible()
                expect(page.get_by_text("Datei hochladen", exact=True)).to_be_visible()
                expect(page.get_by_text("Foto vom Typenschild hochladen", exact=True)).to_be_visible()
                assert "#" not in page.url
                assert page.evaluate("document.documentElement.scrollWidth") == 390
                page.get_by_role("button", name="Chat öffnen").click()
                expect(page.get_by_role("heading", name="Hardware-Abnahme")).to_be_visible()
                page.get_by_text("Chatverlauf", exact=True).click()
                expect(page.get_by_text("<img src=x onerror=alert(1)>", exact=True)).to_be_visible()
                assert page.locator("#turns img").count() == 0

                page.get_by_role("button", name="Integration").click()
                expect(page.get_by_role("heading", name="GitHub-Run wartet auf Freigabe")).to_be_visible()
                page.get_by_role("button", name="Diesen GitHub-Run überwachen").click()
                expect(page.get_by_role("heading", name="GitHub-Überwachung läuft")).to_be_visible()
                monitor.poll_once()
                expect(page.get_by_role("heading", name="GitHub-Workflow erfolgreich")).to_be_visible(timeout=7000)
                page.reload()
                expect(page.get_by_text("Erfolgreich", exact=True)).to_be_visible()
                page.get_by_role("button", name="Als gesehen markieren").click()
                expect(page.get_by_text("Derzeit ist keine Eingabe oder Prüfung offen.")).to_be_visible()
                page.get_by_role("button", name="SSH-Vorbereitung").click()
                expect(page.get_by_text("Prüfmodus · Ausführung gesperrt")).to_be_visible()
                expect(page.locator("#targets")).to_have_text("lab")
                page.get_by_role("button", name="SSH-Testsystem").click()
                expect(page.get_by_role("heading", name="SSH-Auftrag zur Prüfung")).to_be_visible()
                expect(page.get_by_text("operator@lab.example.invalid:22", exact=True)).to_be_visible()
                expect(page.get_by_text("Niedriges Risiko", exact=True)).to_be_visible()
                expect(page.get_by_text("uptime", exact=True)).to_be_visible()
                page.get_by_text("Prüfsummen", exact=True).click()
                expect(page.get_by_text("Batch SHA-256", exact=False)).to_be_visible()
                assert page.get_by_role("button", name="Ausführen", exact=True).count() == 0
                assert page.evaluate("document.documentElement.scrollWidth") == 390
                assert not console_errors
            finally:
                chromium.close()
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()
