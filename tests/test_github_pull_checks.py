"""Commit-bound PR check aggregation and colour replies in an isolated chat."""
import pytest

from worker import github_pull_checks
from worker.chat_sync import ChatSnapshot, ChatStore
from worker.chat_task_classifier import TaskDecision, pending_ci
from worker.chat_tasks import TaskLedger, identity
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.task_dashboard import task_view

PULL = "https://github.com/acme/heating/pull/11"
CHECKS = PULL + "/checks"
RUN = "https://github.com/acme/heating/actions/runs/"
ANSWER = (
    "Die Anpassung der Stellintervalle ist jetzt in allen drei Aktorskripten implementiert.\n\n"
    f"[**PR #11 – Beschleunigte Sollwertübernahme**]({PULL}) ist erstellt.\n\n"
    "Bitte den CI-Workflow überwachen und `grün` oder `rot` melden.\n\n"
    "**Gesamtstand**\n\nTimeout-Wiederherstellung\n\nGemergt\n\n"
    "Snapshot-Collector\n\nAnpassung beim Deployment"
)
HEAD = "a" * 40


def check(name, run, outcome="SUCCESS", *, required=True):
    return {"__typename": "CheckRun", "name": name, "detailsUrl": RUN + run + "/job/1",
            "status": "IN_PROGRESS" if outcome is None else "COMPLETED",
            "conclusion": outcome, "isRequired": required}


def payload(checks, *, head=HEAD, commit=HEAD, more=False, state="SUCCESS"):
    return {"data": {"repository": {"pullRequest": {
        "url": PULL, "headRefOid": head, "commits": {"nodes": [{"commit": {
            "oid": commit, "statusCheckRollup": {"state": state, "contexts": {
                "pageInfo": {"hasNextPage": more}, "nodes": checks,
            }},
        }}]},
    }}}}


@pytest.mark.parametrize(("second", "required", "rollup", "commit", "more", "expected"), [
    ("SUCCESS", True, "SUCCESS", HEAD, False, "success"),
    ("FAILURE", True, "FAILURE", HEAD, False, "failure"),
    ("FAILURE", False, "FAILURE", HEAD, False, "success"),
    (None, True, "PENDING", HEAD, False, "pending"),
    ("SUCCESS", True, "SUCCESS", "b" * 40, False, "unavailable"),
    ("SUCCESS", True, "SUCCESS", HEAD, True, "incomplete"),
    ("CANCELLED", True, "FAILURE", HEAD, False, "unknown"),
])
def test_aggregate_requires_a_verified_head_and_complete_required_checks(
        second, required, rollup, commit, more, expected):
    data = payload([check("Test", "123"), check("Build", "124", second, required=required)],
                   state=rollup, commit=commit, more=more)
    result = github_pull_checks.parse_pull_checks(data, CHECKS)
    assert result["state"] == expected
    if expected != "unavailable":
        assert [row["run_url"] for row in result["checks"]] == [RUN + "123", RUN + "124"]


def test_explicit_colour_request_from_pr11_ignores_table_labels():
    decision = pending_ci(ANSWER, result_request_only=True)
    assert decision.action == "WAIT_GITHUB_ACTIONS"
    assert decision.github_pull_checks_url == CHECKS
    assert pending_ci(ANSWER + "\n\nGet-Process", result_request_only=True) is None


@pytest.mark.parametrize(("outcome", "colour", "observed", "revoke", "prompt"), [
    ("SUCCESS", "grün", True, False, "Status prüfen"), ("FAILURE", "rot", True, False, "Status prüfen"),
    ("SUCCESS", "grün", False, False, "Status prüfen"), ("SUCCESS", None, True, True, "Status prüfen"),
    ("SUCCESS", "grün", True, False, "weiter"),
])
def test_monitor_repairs_pr11_and_persists_results_for_the_current_chat(
        tmp_path, monkeypatch, outcome, colour, observed, revoke, prompt):
    store = ChatStore(tmp_path / "chat.sqlite")
    store.outbox.set_auto("chat-a", True)
    store.put(ChatSnapshot(tab_id=5, conversation_id="chat-a", title="PR #11", generating=False,
                           document_nonce="1" * 36, completed_message_id="a1" if observed else None,
                           messages=[{"role": "user", "message_id": "u1", "text": prompt, "complete": True},
                                     {"role": "assistant", "message_id": "a1", "text": ANSWER, "complete": True}]))
    for event in store.completions():
        store.outbox.observe_completion(event)
        store.acknowledge_completion(event)
    ledger = TaskLedger(store)
    message = store.messages(5)[-1]
    key = identity("chat-a", message)
    ledger.begin(5, "chat-a", message)
    ledger.update(key, "DONE", TaskDecision("NO_ACTION", "Keine Folgeaktion", "Fixture", "", False))
    ledger.repair_current_ci_tasks()
    assert ledger.list()[0]["action"] == "WAIT_GITHUB_ACTIONS"
    ready = False

    def cli(*args):
        assert args[:4] == ("api", "graphql", "--hostname", "github.com")
        assert args[-6:] == ("-f", "owner=acme", "-f", "repo=heating", "-F", "number=11")
        if ready and revoke:
            store.outbox.set_auto("chat-a", False)
        return payload([check("Test", "123"), check("Build", "124", outcome if ready else None)],
                       state=outcome if ready else "PENDING")

    monkeypatch.setattr(github_pull_checks, "github_cli_json", cli)
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    monitor.poll_chat_ci = links.poll_chat_ci
    monitor.poll_once()
    initial = links.pull_result(key)
    assert initial["state"] == "pending"
    assert task_view(ledger.list()[0], None, pull_result=initial)["headline"] == "PR-Checks werden überwacht"
    assert store.outbox.suggested_reply(5, "chat-a", "a1", message["sha256"]) is None

    ready = True
    links.pull_progress.clear()
    monitor.poll_once()
    result = links.pull_result(key)
    assert result["state"] == ("paused" if revoke else outcome.lower())
    assert store.outbox.suggested_reply(5, "chat-a", "a1", message["sha256"]) == colour
    # A previous "Weiter" may lead into CI. The continuation loop guard still
    # applies when the new proposal is another "Weiter".
    automatic = store.outbox.ready_reply(5, "chat-a")
    assert (automatic["text"] if automatic else None) == (colour if observed else None)
    if colour and automatic is None:
        store.outbox.send_suggestion(5, "chat-a", "a1", message["sha256"], colour)
        assert store.outbox.ready_reply(5, "chat-a")["text"] == colour
    assert store.outbox.ready_reply(5, "chat-other") is None


@pytest.mark.parametrize("matches_source", [False, True])
def test_current_exact_run_colour_request_is_monitored_without_confirmation(tmp_path, matches_source):
    store = ChatStore(tmp_path / "chat.sqlite")
    store.outbox.set_auto("chat-a", True)
    answer = f"CI-Status prüfen\n\n[Workflow]({RUN}123)\n\nBitte das Ergebnis mit `grün` oder `rot` melden."
    store.put(ChatSnapshot(tab_id=5, conversation_id="chat-a", title="CI", generating=False,
                           document_nonce="1" * 36,
                           messages=[{"role": "assistant", "message_id": "a1", "text": answer, "complete": True}]))
    ledger = TaskLedger(store)
    message = store.messages(5)[-1]
    key = identity("chat-a", message)
    ledger.begin(5, "chat-a", message)
    ledger.update(key, "DONE", TaskDecision(
        "WAIT_GITHUB_ACTIONS", "CI abwarten", "Fixture", "", False, github_run_url=RUN + ("123" if matches_source else "124"),
        run_resolution="unique",
    ))
    monitor = GitHubRunMonitor(store, start_thread=False)
    links = TaskRunLinks(store, monitor)
    monitor.poll_chat_ci = links.poll_chat_ci
    monitor.poll_once()
    link = links.status(key)
    if matches_source:
        assert link["url"] == RUN + "123" and link["approved"]
        assert link["run"]["status"] == "PENDING"
    else:
        assert link is None and not monitor.list()
