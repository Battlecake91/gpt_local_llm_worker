"""Drive the real MV3 extension and worker against an isolated test chat."""
from __future__ import annotations

import json
import secrets
import shutil
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import uvicorn

from worker.chat_sync import ChatStore, create_app
from worker.chat_task_classifier import ChatTaskClassifier
from worker.chat_tasks import ChatTaskEngine
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.acceptance

ROOT = Path(__file__).resolve().parents[2]
CHAT = "worker-acceptance"
CHAT_URL = "https://chatgpt.com/c/" + CHAT
RUN = "https://github.com/acme/worker-fixture/actions/runs/123"
NEW_RUN = "https://github.com/acme/worker-fixture/actions/runs/124"


def until(predicate, description, timeout=18):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = predicate()
        if result:
            return result
        time.sleep(0.075)
    pytest.fail("Zeitlimit: " + description)


@dataclass
class RunningChat:
    page: playwright.Page
    store: ChatStore
    tasks: ChatTaskEngine
    links: TaskRunLinks
    monitor: GitHubRunMonitor
    github_state: dict
    github_requests: list
    ollama_requests: list

    def wait_for(self, predicate, description):
        def tick():
            self.tasks.tick()
            self.monitor.poll_once()
            return predicate()
        return until(tick, description)

    def submit(self, text):
        self.page.locator("#prompt-textarea").fill(text)
        self.page.locator("#composer-submit-button").click()

    def task(self, action):
        return next((task for task in self.tasks.ledger.list({CHAT})
                     if task["status"] == "DONE" and task["action"] == action), None)

    def wait_for_reply(self, text, *, count=1):
        def delivered():
            with self.store.connect() as db:
                return db.execute("""SELECT text,observed_message_id FROM chat_outbound
                    WHERE conversation_id=? AND status='SENT' AND text=?
                    ORDER BY rowid DESC LIMIT 1""", (CHAT, text)).fetchone()
        reply, observed = self.wait_for(delivered, f"Zustellbeleg für {text}")
        assert reply == text and observed
        playwright.expect(self.page.locator(f'[data-message-id="{observed}"]')).to_have_text(text)
        self.wait_for(lambda: any(turn["message_id"] == observed
                                  for turn in self.store.messages(self.store.list()[0]["tab_id"])),
                      "versandter Beitrag zurück in der Chat-Synchronisierung")
        with self.store.connect() as db:
            assert db.execute("SELECT count(*) FROM chat_outbound").fetchone()[0] == count
        playwright.expect(self.page.get_by_text(text, exact=True)).to_have_count(1)
        assert self.page.locator("body").get_attribute("data-unrelated-click") is None


@pytest.fixture
def chat(tmp_path, request):
    store = ChatStore(tmp_path / "chat.sqlite")
    scenario = request.param
    profile = tmp_path / "profiles.json"
    profile.write_text(json.dumps({"active": "acceptance", "profiles": [{
        "name": "acceptance", "url": "http://127.0.0.1:11434", "model": "fixture",
        "timeout_seconds": 5, "auth_env": None,
    }]}), encoding="utf-8")
    github_state = {"status": "completed", "conclusion": "success", "run_attempt": 2}
    github_requests, ollama_requests = [], []

    def github(req):
        github_requests.append(req)
        assert req.method == "GET"
        assert req.url.host == "api.github.com"
        if scenario == "ci-new" and req.url.path == "/repos/acme/worker-fixture/actions/runs/123":
            return httpx.Response(200, json={"id": 123, "html_url": RUN, "status": "completed",
                                             "conclusion": "failure", "run_attempt": 2})
        candidate = NEW_RUN if scenario == "ci-new" else RUN
        run_id = int(candidate.rsplit("/", 1)[1])
        assert req.url.path == f"/repos/acme/worker-fixture/actions/runs/{run_id}"
        return httpx.Response(200, json={"id": run_id, "html_url": candidate,
                                         "name": "Fixture workflow", **github_state})

    def ollama(req):
        ollama_requests.append(req)
        assert req.method == "POST" and req.url.path == "/api/chat"
        needs_input = scenario == "input"
        command = scenario == "command"
        decision = {
            "action": {"input": "USER_INPUT_REQUIRED", "command": "REVIEW_COMMAND",
                       "ci": "WAIT_GITHUB_ACTIONS"}.get(
                scenario, "CONTINUE_REQUIRED"),
            "title": "Weitere Prüfung", "reason": "Foto fehlt" if needs_input else "Nächster Schritt offen",
            "github_run_url": RUN if scenario == "ci" else None,
            "summary": None, "suggested_next_step": "Prüfung fortsetzen",
            "required_input": "Foto vom Typenschild hochladen" if needs_input else None,
            "required_input_kind": "FILE_UPLOAD" if needs_input else None,
            "command_indices": [1] if command else [], "risk": "LOW" if command else None,
        }
        return httpx.Response(200, json={"message": {"content": json.dumps(decision)}})

    # Allocate a private loopback port, even if the normal worker is running.
    with (socket.socket() as listener,
          httpx.Client(transport=httpx.MockTransport(github)) as github_client,
          httpx.Client(transport=httpx.MockTransport(ollama)) as ollama_client,
          playwright.sync_playwright() as browser):
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        extension_path = tmp_path / "extension"
        shutil.copytree(ROOT / "extension-active", extension_path)
        for filename in ("manifest.json", "background.js"):
            file = extension_path / filename
            source = file.read_text(encoding="utf-8")
            assert source.count("http://127.0.0.1:8766") == 1
            file.write_text(source.replace("http://127.0.0.1:8766", base), encoding="utf-8")

        context = browser.chromium.launch_persistent_context(
            str(tmp_path / "profile"), channel="chromium", headless=True,
            args=[f"--disable-extensions-except={extension_path}", f"--load-extension={extension_path}",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                  "--no-proxy-server", "--disable-background-networking"],
        )
        try:
            sw = next(iter(context.service_workers), None) or context.wait_for_event("serviceworker", timeout=10000)
            extension_id = sw.url.split("/")[2]
            monitor = GitHubRunMonitor(store, interval=5, client=github_client, start_thread=False)
            links = TaskRunLinks(store, monitor)
            tasks = ChatTaskEngine(store, ChatTaskClassifier(profile, ollama_client),
                                   direct_task=links.enroll_requested, direct_recovery=links.recover_current)
            token = secrets.token_hex(32)
            server = uvicorn.Server(uvicorn.Config(create_app(store, token, extension_id),
                                                   log_level="warning", access_log=False, lifespan="off",
                                                   ws="none"))
            server_thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            server_thread.start()
            try:
                until(lambda: server.started, "Worker-API gestartet")
                html = Path(__file__).with_name("chat.html").read_text(encoding="utf-8")
                context.route("https://chatgpt.com/**", lambda route:
                              route.fulfill(content_type="text/html", body=html)
                              if route.request.url == CHAT_URL else route.abort())
                page = context.new_page()
                page.goto(CHAT_URL, wait_until="load")
                page.locator("body").evaluate("(node, scenario) => node.dataset.scenario = scenario", scenario)
                popup = context.new_page()
                popup.goto(f"chrome-extension://{extension_id}/popup.html")
                popup.locator("#token").fill(token)
                popup.locator("#save").click()
                playwright.expect(popup.locator("#connection")).to_have_text("Worker verbunden")
                playwright.expect(popup.locator("#chat-tabs option:checked")).to_contain_text(
                    "Isolierter Worker-Testchat")
                popup.locator("#toggle").click()
                playwright.expect(popup.locator("#toggle")).to_have_text("Deaktivieren")

                running = RunningChat(page, store, tasks, links, monitor, github_state, github_requests, ollama_requests)
                running.wait_for(lambda: store.list() and
                                 store.messages(store.list()[0]["tab_id"])[-1]["complete"],
                                 "stabiler synchronisierter Startverlauf")
                assert tasks.ledger.list() == []
                yield running
            finally:
                tasks.shutdown()
                server.should_exit = True
                server_thread.join(5)
                assert not server_thread.is_alive()
        finally:
            context.close()


@pytest.mark.parametrize("chat", ["ci"], indirect=True)
def test_ci_rerun_reaches_the_chat_without_a_confirmation_click(chat):
    chat.monitor.watch(RUN)
    chat.monitor.poll_once()
    assert chat.monitor.list(RUN)[0]["conclusion"] == "success"
    chat.store.outbox.set_auto(CHAT, True)
    chat.github_state.update(conclusion="failure", run_attempt=3)
    chat.submit("Kannst du den Test erneut starten und mich bitten diesen zu überwachen?")
    chat.wait_for_reply("rot")
    task = chat.task("WAIT_GITHUB_ACTIONS")
    assert task and task["run_resolution"] == "direct_request"
    assert chat.monitor.list(RUN)[0]["run_attempt"] == 3
    assert len(chat.github_requests) == 2 and not chat.ollama_requests


@pytest.mark.parametrize("chat", ["ci-new"], indirect=True)
@pytest.mark.parametrize(("conclusion", "reply"), [("success", "grün"), ("failure", "rot")])
def test_new_ci_posts_only_the_confirmed_result_after_the_run_finishes(chat, conclusion, reply):
    chat.monitor.watch(RUN)
    chat.monitor.poll_once()
    assert chat.monitor.list(RUN)[0]["conclusion"] == "failure"
    chat.store.outbox.set_auto(CHAT, True)
    chat.github_state.update(status="in_progress", conclusion=None, run_attempt=1)
    chat.submit("Erstelle einen neuen einfachen CI der grün wird und bitte mich um überwachung.")
    chat.wait_for(lambda: any(run["status"] == "in_progress" for run in chat.monitor.list(NEW_RUN)),
                  "neuen, laufenden CI-Run ohne Klick aufnehmen")
    task = chat.task("WAIT_GITHUB_ACTIONS")
    assert task and task["run_resolution"] == "direct_request"
    assert chat.links.get(task["task_id"])["url"] == NEW_RUN
    assert chat.store.outbox.ready_reply(task["tab_id"], CHAT) is None
    playwright.expect(chat.page.locator('[data-message-author-role="user"]')).to_have_count(2)
    chat.github_state.update(status="completed", conclusion=conclusion)
    chat.wait_for_reply(reply)
    assert chat.monitor.list(NEW_RUN)[0]["conclusion"] == conclusion
    assert len([request for request in chat.github_requests if request.url.path.endswith("/124")]) >= 2
    assert not chat.ollama_requests


@pytest.mark.parametrize("chat", ["ci"], indirect=True)
def test_short_ci_follow_up_rechecks_the_same_run_and_posts_the_current_result(chat):
    chat.store.outbox.set_auto(CHAT, True)
    chat.submit(f"Überwache diesen GitHub-Actions-Run: {RUN}")
    chat.wait_for_reply("grün")
    chat.github_state.update(conclusion="failure", run_attempt=4)
    chat.submit("Bitte mich erneut um den Woprkflow")
    chat.wait_for_reply("rot", count=2)
    newest, oldest = chat.tasks.ledger.list({CHAT})
    assert oldest["run_resolution"] == "direct_request"
    assert newest["run_resolution"] == "direct_follow_up"
    assert chat.monitor.list(RUN)[0]["run_attempt"] == 4
    assert len(chat.github_requests) == 2 and not chat.ollama_requests


@pytest.mark.parametrize("chat", ["ci"], indirect=True)
@pytest.mark.parametrize("recover", [False, True])
def test_repeat_posts_ci_result_for_the_current_observed_turn(chat, recover):
    chat.submit(f"Überwache diesen GitHub-Actions-Run: {RUN}")
    chat.wait_for(lambda: chat.task("WAIT_GITHUB_ACTIONS"), "ursprünglicher CI-Auftrag erfasst")
    assert chat.monitor.list(RUN)[0]["run_attempt"] == 2
    chat.store.outbox.set_auto(CHAT, True)
    chat.github_state.update(conclusion="failure", run_attempt=4)
    if recover:
        chat.tasks.direct_task = None
        chat.tasks.direct_recovery = None
    chat.submit("wiederholen")
    if recover:
        pending = chat.wait_for(lambda: next((task for task in chat.tasks.ledger.list({CHAT})
                                             if task.get("run_resolution") == "selected"), None),
                                "offenen Vorschlag vor Wiederaufnahme speichern")
        live, = chat.store.list()
        assert chat.links.propose(pending, live, chat.store.messages(live["tab_id"]))
        assert not chat.links.get(pending["task_id"])["approved"]
        assert len(chat.github_requests) == 1
        chat.tasks.direct_task = chat.links.enroll_requested
        chat.tasks.direct_recovery = chat.links.recover_current
    chat.wait_for_reply("rot")
    newest = chat.tasks.ledger.list({CHAT})[0]
    assert newest["run_resolution"] == "direct_follow_up"
    assert chat.links.get(newest["task_id"])["approved"]
    assert chat.monitor.list(RUN)[0]["run_attempt"] == 4
    assert len(chat.github_requests) == 2
    assert len(chat.ollama_requests) == int(recover)


@pytest.mark.parametrize("chat", ["continue"], indirect=True)
def test_suggestion_can_be_sent_once_while_automatic_replies_are_off(chat):
    assert not chat.store.outbox.auto_enabled(CHAT)
    chat.submit("Was ist der nächste Schritt?")
    task = chat.wait_for(lambda: chat.task("CONTINUE_REQUIRED"), "Fortsetzung erkannt")
    messages = chat.store.messages(task["tab_id"])
    origin = next(turn for turn in messages if turn["message_id"] == task["message_id"])
    address = (task["tab_id"], CHAT, origin["message_id"], origin["sha256"])
    assert chat.store.outbox.suggested_reply(*address) == "Weiter"
    assert chat.store.outbox.ready_reply(task["tab_id"], CHAT) is None
    # Same worker entry point as the desktop GUI button covered by the Qt smoke test.
    chat.store.outbox.send_suggestion(*address, "Weiter")
    chat.wait_for_reply("Weiter")
    assert len(chat.ollama_requests) == 1 and not chat.github_requests


@pytest.mark.parametrize("chat", ["continue"], indirect=True)
def test_open_work_continues_once_when_the_chat_is_opted_in(chat):
    chat.store.outbox.set_auto(CHAT, True)
    chat.submit("Was ist der nächste Schritt?")
    chat.wait_for_reply("Weiter")
    assert chat.task("CONTINUE_REQUIRED")
    assert len(chat.ollama_requests) == 1 and not chat.github_requests


@pytest.mark.parametrize("chat", ["input"], indirect=True)
def test_a_request_for_user_input_never_sends_a_short_reply(chat):
    chat.store.outbox.set_auto(CHAT, True)
    chat.submit("Was brauchst du noch?")
    task = chat.wait_for(lambda: chat.task("USER_INPUT_REQUIRED"), "Rückfrage erkannt")
    pending, = chat.tasks.ledger.pending_user_actions()
    assert pending["chat_title"] == "Isolierter Worker-Testchat"
    assert pending["required_input_kind"] == "FILE_UPLOAD"
    assert chat.store.outbox.ready_reply(task["tab_id"], CHAT) is None
    with chat.store.connect() as db:
        assert db.execute("SELECT count(*) FROM chat_outbound").fetchone()[0] == 0
    playwright.expect(chat.page.locator('[data-message-author-role="user"]')).to_have_count(2)


@pytest.mark.parametrize("chat", ["command"], indirect=True)
def test_original_multiline_command_reaches_review_without_sending(chat):
    chat.store.outbox.set_auto(CHAT, True)
    chat.submit("Gib mir PowerShell-Befehle zur Hardware-Übersicht.")
    task = chat.wait_for(lambda: chat.task("REVIEW_COMMAND"), "Befehlsprüfung erkannt")
    command, = task["commands"]
    assert command["shell"] == "powershell"
    assert command["text"] == "Get-CimInstance Win32_ComputerSystem\nGet-CimInstance Win32_OperatingSystem"
    assert chat.store.outbox.ready_reply(task["tab_id"], CHAT) is None
    playwright.expect(chat.page.locator('[data-message-author-role="user"]')).to_have_count(2)


@pytest.mark.parametrize("chat", ["ci-pr"], indirect=True)
def test_pr_checks_remain_a_ci_wait_with_no_command_or_inferred_run(chat):
    chat.store.outbox.set_auto(CHAT, True)
    chat.submit("Was ist der nächste Schritt?")
    task = chat.wait_for(lambda: chat.task("WAIT_GITHUB_ACTIONS"), "PR-Checks erkannt")
    assert task["github_pull_checks_url"] == "https://github.com/acme/worker-fixture/pull/8/checks"
    assert not task["commands"] and not task["github_run_url"]
    assert chat.links.get(task["task_id"]) is None
    assert not chat.tasks.ledger.pending_user_actions()
    assert chat.store.outbox.ready_reply(task["tab_id"], CHAT) is None
    assert not chat.github_requests and not chat.ollama_requests
