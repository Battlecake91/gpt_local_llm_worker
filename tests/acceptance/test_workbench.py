"""Use the packaged workbench in isolated Chromium against the real loopback API."""
import base64
import json
import re
import socket
import threading

import httpx
import pytest
import uvicorn

from test_active_chat import until
from worker.chat_outbound import DraftClaim, DraftReceipt
from worker.chat_runtime import ChatRuntime
from worker.chat_sync import ChatMessage, ChatSnapshot, ChatStore
from worker.chat_task_classifier import ChatTaskClassifier, TaskDecision
from worker.chat_tasks import ChatTaskEngine, identity
from worker.chat_web import create_web_app
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.live_approval import LiveTargetBinding
from worker.ssh_chat_diagnostics import ChatDiagnostics
from worker.ssh_rehearsal import SSHRehearsal, TEST_TARGET
from worker.ssh_transport import SSHHostConfig, SSHRunResult

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.acceptance
RUN = "https://github.com/acme/worker/actions/runs/123"


def seed(runtime, tab_id, cid, title, text, decision, *, paired=False):
    messages = [ChatMessage(role="assistant", message_id="answer-1", text=text, complete=True)]
    if paired:
        messages.insert(0, ChatMessage(role="user", message_id="prompt-1", text="Wie läuft der Test?", complete=True))
    runtime.store.put(ChatSnapshot(
        tab_id=tab_id, conversation_id=cid, title=title, generating=False,
        document_nonce="1" * 36 if paired else None, messages=messages,
    ))
    message = runtime.store.messages(tab_id)[-1]
    runtime.tasks.ledger.begin(tab_id, cid, message)
    key = identity(cid, message)
    runtime.tasks.ledger.update(key, "DONE", decision)
    return key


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
        classifier = ChatTaskClassifier(tmp_path / "profiles.json", network, ssh_test=True)
        tasks = ChatTaskEngine(store, classifier)
        public_key = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode("ascii")
        target = LiveTargetBinding("lab", "lab.example.invalid", 22, "operator", "ssh-ed25519 " + public_key)
        key_file = tmp_path / "identity"
        key_file.touch()

        class FixtureDiagnosticsRunner:
            def run(self, argv, timeout, limit, *, stdin_data):
                assert stdin_data == b"fixture-password\n"
                return SSHRunResult(0, "pool: fixture\nstate: ONLINE\n", "", False, False)

        diagnostics = ChatDiagnostics({
            "nas": SSHHostConfig("nas", "nas.example.test", "operator", 22, key_file, target.host_public_key),
        }, FixtureDiagnosticsRunner())
        runtime = ChatRuntime(store, tasks, monitor, TaskRunLinks(store, monitor), "a" * 32, "b" * 64,
                              {target.host_id: target, TEST_TARGET.host_id: TEST_TARGET},
                              SSHRehearsal(tmp_path / "ssh-test.sqlite3"), diagnostics)
        seed(runtime, 5, "receipt", "Hardware-Abnahme", "<img src=x onerror=alert(1)>",
             TaskDecision("USER_INPUT_REQUIRED", "Typenschild fehlt", "Foto fehlt", "fixture", False,
                          required_input="Foto vom Typenschild hochladen", required_input_kind="FILE_UPLOAD"))
        seed(runtime, 6, "ci", "Integration", "Der Workflow läuft. " + RUN,
             TaskDecision("WAIT_GITHUB_ACTIONS", "Worker CI", "GitHub-Run prüfen", "fixture", False, RUN),
             paired=True)
        seed(runtime, 8, "old", "Früherer Chat", "Bitte auswählen.",
             TaskDecision("USER_INPUT_REQUIRED", "Auswahl treffen", "Fixture", "", False))
        store.remove(8)
        checks = "https://github.com/acme/worker/pull/9/checks"
        pull_id = seed(runtime, 9, "pull", "Pull Request", "CI abwarten.",
                       TaskDecision("WAIT_GITHUB_ACTIONS", "PR", "Fixture", "", False,
                                    run_resolution="pull_request", github_pull_checks_url=checks))
        with store.connect() as db:
            db.execute("INSERT INTO task_github_pull_results VALUES (?,?,?,?,?,?)",
                       (pull_id, checks, "b" * 40, "pending", json.dumps([
                           {"name": "Build Linux", "state": "success", "required": True, "run_url": RUN},
                           {"name": "Build Windows", "state": "pending", "required": True, "run_url": RUN + "4"},
                       ]), 1))
        seed(runtime, 7, "lab", "SSH-Testsystem", json.dumps({
            "schema_version": 1, "kind": "ssh_batch", "request_id": "lab-check", "target": "lab",
            "working_directory": "/srv/lab", "description": "Synthetische Prüfung",
            "commands": [{"id": "read", "command": "uptime", "timeout_seconds": 4}],
        }), TaskDecision("NO_ACTION", "Analyse fertig", "", "fixture", False))
        probe_text = json.dumps({
            "schema_version": 1, "kind": "ssh_batch", "request_id": "probe-1",
            "target": "ssh-test", "working_directory": "/tmp", "description": "Fixture",
            "commands": [{"id": "datasets", "command": "zfs list", "timeout_seconds": 5}],
        })
        probe_message = {"role": "assistant", "message_id": "answer-1", "text": probe_text, "complete": True}
        seed(runtime, 10, "ssh-probe", "SSH-Probe", probe_text, classifier.classify([probe_message]))
        zfs = 'ssh -t operator@nas "sudo zfs list -t all -o name,used,avail -s name"'
        seed(runtime, 11, "zfs", "ZFS-Diagnose", f"```bash\n{zfs}\n```",
             TaskDecision("NO_ACTION", "Analyse fertig", "", "fixture", False), paired=True)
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
                expect(page.get_by_text("Build Linux", exact=True)).to_be_visible()
                expect(page.get_by_text("Build Windows", exact=True)).to_be_visible()
                expect(page.get_by_text("Früherer Chat", exact=True)).to_be_hidden()
                page.get_by_text("Ältere und weitere Hinweise", exact=True).click()
                expect(page.get_by_text("Früherer Chat", exact=True)).to_be_visible()
                page.get_by_role("button", name="Angezeigte Hinweise als gesehen markieren").click()
                expect(page.get_by_text("Ältere und weitere Hinweise", exact=True)).to_be_hidden()
                assert "#" not in page.url
                assert page.evaluate("document.documentElement.scrollWidth") == 390
                hardware_action = page.locator("#pending article").filter(has_text="Hardware-Abnahme")
                hardware_action.get_by_role("button", name="Chat öffnen").click()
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
                checkbox = page.get_by_role("checkbox", name="Autoantwort für diesen Chat")
                checkbox.check()
                until(lambda: store.outbox.auto_enabled("ci"), "Chat-Opt-in gespeichert")
                page.get_by_role("button", name="„grün“ senden").click()
                replies = page.get_by_role("region", name="Kurzantworten")
                expect(replies.get_by_text("„grün“ · In Warteschlange", exact=False)).to_be_visible()
                job = store.outbox.ready_reply(6, "ci")
                claim = store.outbox.claim(job["job_id"], DraftClaim(
                    tab_id=6, conversation_id="ci", document_nonce="1" * 36, text="grün", approved_reply=True))
                assert store.outbox.finish(job["job_id"], DraftReceipt(
                    claim_id=claim["claim_id"], status="SENT", observed_message_id="observed-reply"))
                expect(replies.get_by_text("„grün“ · Im Chat angekommen", exact=False)).to_be_visible(timeout=7000)
                page.reload()
                expect(page.locator("#runs").get_by_text("Erfolgreich", exact=True)).to_be_visible()
                hardware_action.get_by_role("button", name="Als gesehen markieren").click()
                expect(page.get_by_text("Foto vom Typenschild hochladen", exact=True)).to_be_hidden()
                page.get_by_role("button", name="SSH-Vorbereitung").click()
                expect(page.get_by_text("Prüfmodus · Ausführung gesperrt")).to_be_visible()
                expect(page.get_by_text("py -m worker.ssh_zpool_probe --help", exact=True)).to_be_visible()
                expect(page.locator("#targets")).to_have_text("lab")
                expect(page.get_by_role("textbox", name="Testprompt")).to_have_value(
                    re.compile("zfs list"))
                page.get_by_role("button", name="ZFS-Diagnose").click()
                expect(page.get_by_role("heading", name="ZFS-Befehl zur Prüfung")).to_be_visible()
                preview = page.get_by_role("region", name="SSH-Vorschau")
                expect(preview.get_by_text(zfs, exact=True)).to_be_visible()
                expect(preview.get_by_text("Mittleres Risiko", exact=True)).to_be_visible()
                expect(preview.get_by_role("button", name="Probe simulieren")).to_have_count(0)
                page.get_by_role("combobox", name="SSH-Ziel").select_option("nas")
                page.get_by_label("Sudo-Passwort").fill("fixture-password")
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="SSH-Befehl ausführen").click()
                editor = page.get_by_role("textbox", name="Nachricht")
                expect(editor).to_have_value(re.compile("pool: fixture"))
                assert runtime.store.outbox.pending(11, "zfs") is None
                editor.fill(editor.input_value() + "\nBitte auswerten.")
                page.get_by_role("button", name="Entwurf an Bridge übergeben").click()
                expect(page.get_by_text("Entwurf wartet im Bridge-Popup auf Bestätigung.")).to_be_visible()
                assert runtime.store.outbox.pending(11, "zfs")["text"].endswith("Bitte auswerten.")
                page.get_by_role("button", name="SSH-Testsystem").click()
                expect(page.get_by_role("heading", name="SSH-Auftrag zur Prüfung")).to_be_visible()
                expect(page.get_by_text("operator@lab.example.invalid:22", exact=True)).to_be_visible()
                expect(page.get_by_text("Niedriges Risiko", exact=True)).to_be_visible()
                expect(preview.get_by_text("uptime", exact=True)).to_be_visible()
                page.get_by_text("Prüfsummen", exact=True).click()
                expect(page.get_by_text("Batch SHA-256", exact=False)).to_be_visible()
                assert page.get_by_role("button", name="Ausführen", exact=True).count() == 0
                page.get_by_role("button", name="SSH-Probe").click()
                expect(page.get_by_role("heading", name="SSH-Testauftrag")).to_be_visible()
                page.get_by_role("button", name="Probe simulieren").click()
                expect(page.get_by_text("Simulation erfolgreich", exact=True)).to_be_visible()
                expect(page.get_by_text("mock/data", exact=False)).to_be_visible()
                expect(page.get_by_role("button", name="Probe simulieren")).to_have_count(0)
                assert not runtime.tasks.ledger.pending_user_actions()
                assert page.evaluate("document.documentElement.scrollWidth") == 390
                assert not console_errors
            finally:
                chromium.close()
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()
