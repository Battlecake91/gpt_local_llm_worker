"""Verify PR checks, exact run enrollment and fixed replies with isolated fixtures."""
import httpx
import pytest

from worker import github_pull_checks
from worker.chat_sync import ChatSnapshot, ChatStore
from worker.chat_task_classifier import pending_ci
from worker.chat_tasks import TaskLedger, identity
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.task_dashboard import task_view

PULL = "https://github.com/acme/heating/pull/10"
CHECKS = PULL + "/checks"
RUN = "https://github.com/acme/heating/actions/runs/123"
ANSWER = "[CI für PR #10](https://github.com/acme/heating/actions)\n\nBitte das Ergebnis mit `grün` oder `rot` melden."
HEAD = "a" * 40


@pytest.mark.parametrize(("scenario", "state"), [
    ("waiting", "pending"), ("empty", "missing"), ("wrong_repo", "ambiguous"),
    ("multiple_runs", "ambiguous"), ("wrong_pr", "unavailable"),
    ("wrong_head", "unavailable"), ("completed", "verified"),
])
def test_pr_verification_requires_exact_repo_head_and_single_run(monkeypatch, scenario, state):
    check = {"__typename": "CheckRun", "detailsUrl": RUN + "/job/456", "status": "COMPLETED"}
    rollup = [check]
    if scenario == "waiting":
        check["status"] = "IN_PROGRESS"
    if scenario == "empty":
        rollup = []
    if scenario == "wrong_repo":
        check["detailsUrl"] = RUN.replace("acme", "other") + "/job/456"
    if scenario == "multiple_runs":
        rollup.append({**check, "detailsUrl": RUN.replace("/123", "/124") + "/job/457"})

    def cli(*args):
        assert args == ("pr", "view", PULL, "--json", "url,headRefOid,statusCheckRollup")
        return {"url": PULL if scenario != "wrong_pr" else PULL + "1",
                "headRefOid": HEAD, "statusCheckRollup": rollup}

    requests = []

    def api(request):
        requests.append(request)
        assert request.method == "GET"
        assert str(request.url) == "https://api.github.com/repos/acme/heating/actions/runs/123"
        return httpx.Response(200, json={
            "id": 123, "html_url": RUN, "status": "completed", "conclusion": "success",
            "head_sha": HEAD if scenario != "wrong_head" else "b" * 40,
        })

    monkeypatch.setattr(github_pull_checks, "github_cli_json", cli)
    with httpx.Client(transport=httpx.MockTransport(api)) as client:
        assert github_pull_checks.verify_pull_run(CHECKS, client=client) == (
            state, RUN if state == "verified" else None)
    assert len(requests) == int(scenario in {"wrong_head", "completed"})


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize(("conclusion", "colour"), [("success", "grün"), ("failure", "rot")])
@pytest.mark.parametrize("revoke", [False, True])
def test_current_pr_is_checked_automatically_and_result_is_bound_to_the_same_chat(
        tmp_path, monkeypatch, observed, conclusion, colour, revoke):
    store = ChatStore(tmp_path / "chat.sqlite")
    store.outbox.set_auto("chat-a", True)
    snapshot = ChatSnapshot(tab_id=5, conversation_id="chat-a", title="PR #10", generating=False,
                            document_nonce="1" * 36, completed_message_id="a1" if observed else None,
                            messages=[{"role": "user", "message_id": "u1", "text": "Status", "complete": True},
                                      {"role": "assistant", "message_id": "a1", "text": ANSWER, "complete": True}])
    store.put(snapshot)
    for event in store.completions():
        store.outbox.observe_completion(event)
        store.acknowledge_completion(event)
    ledger = TaskLedger(store)
    message = store.messages(5)[-1]
    task_id = identity("chat-a", message)
    ledger.begin(5, "chat-a", message)
    ledger.update(task_id, "DONE", pending_ci(ANSWER))
    github_ready = False

    def cli(*args):
        if github_ready and revoke:
            store.outbox.set_auto("chat-a", False)
        return {"url": PULL, "headRefOid": HEAD, "statusCheckRollup": [
            {"__typename": "CheckRun", "detailsUrl": RUN + "/job/456",
             "status": "COMPLETED" if github_ready else "IN_PROGRESS"}]}

    monkeypatch.setattr(github_pull_checks, "github_cli_json", cli)

    def api(_request):
        return httpx.Response(200, json={"id": 123, "html_url": RUN, "status": "completed",
                                         "conclusion": conclusion, "head_sha": HEAD, "run_attempt": 1})

    with httpx.Client(transport=httpx.MockTransport(api)) as client:
        monitor = GitHubRunMonitor(store, client=client, start_thread=False)
        links = TaskRunLinks(store, monitor)
        monitor.poll_pull_requests = links.poll_pull_requests
        monitor.poll_once()
        assert links.pull_status(task_id) == "pending"
        assert task_view(ledger.list()[0], None, pull_status="pending")["headline"] == "PR-Checks werden überwacht"
        assert store.outbox.ready_reply(5, "chat-a") is None

        github_ready = True
        links.pull_progress.clear()
        monitor.poll_once()
        if revoke:
            assert links.status(task_id) is None
            assert monitor.list() == []
            assert store.outbox.ready_reply(5, "chat-a") is None
            return
        assert links.status(task_id)["url"] == RUN
        assert ledger.list()[0]["run_resolution"] == "direct_pull_request"
        monitor.poll_once()
        assert links.status(task_id)["run"]["conclusion"] == conclusion
        assert store.outbox.suggested_reply(5, "chat-a", "a1", message["sha256"]) == colour
        reply = store.outbox.ready_reply(5, "chat-a")
        assert (reply["text"] if reply else None) == (colour if observed else None)
        assert store.outbox.ready_reply(5, "chat-other") is None
