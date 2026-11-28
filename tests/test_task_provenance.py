"""Provenance must reference the actual answer and correct GitHub source."""
import hashlib

from worker.chat_tasks import identity
from worker.task_provenance import explain_chain


URL = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46179364959"
OTHER = "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/46186527666"


def message(ordinal, mid, text):
    return {
        "ordinal": ordinal, "role": "assistant", "message_id": mid,
        "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "complete": True,
    }


CHAT = {"tab_id": 42, "conversation_id": "the-chat", "title": "CI testen"}


def task(msg, **extra):
    result = {
        "task_id": identity(CHAT["conversation_id"], msg),
        "tab_id": 42, "conversation_id": "the-chat",
        "status": "DONE", "action": "WAIT_GITHUB_ACTIONS",
        "title": "Workflow abwarten",
        "model": "qwen3.5:4b", "reason": "Bitte Workflow überwachen",
    }
    result.update(extra)
    return result


def link(url, approved=False, run=None):
    return {"url": url, "approved": approved, "run": run}


def test_provenance_shows_actual_source_and_earlier_assistant_link():
    earlier = message(1, "a1", "CI-Run ist unter " + URL)
    latest = message(3, "a2", "Warte bitte auf den zuvor genannten Workflow.")
    actual = explain_chain(CHAT, task(latest), [earlier, latest],
                           link(URL, True, {"status": "completed", "conclusion": "success"}))
    assert "Antwort #4" in actual["source"]
    assert "Warte bitte" in actual["source"]
    assert "Ollama (qwen3.5:4b)" in actual["analysis"]
    assert "Assistentenantwort #2" in actual["selection"]
    assert URL in actual["selection"]
    assert "Freigabe über GUI" in actual["consent"]
    assert "SUCCESS" in actual["outcome"]


def test_no_run_is_not_falsely_marked_as_verified():
    latest = message(0, "a2", "Der Run wurde genannt.")
    state = explain_chain(CHAT, task(latest, github_run_url=OTHER), [latest], None)
    assert "keine verifizierte" in state["selection"]
    assert "Kein GitHub-Ergebnis" in state["outcome"]


def test_unapproved_run_cannot_report_another_task_monitor_success():
    latest = message(1, "a2", URL)
    state = explain_chain(CHAT, task(latest), [latest],
                          link(URL, False, {"status": "completed", "conclusion": "success"}))
    assert "Noch keine Freigabe" in state["consent"]
    assert "Kein durch diese Aufgabe bestätigtes" in state["outcome"]
    assert "SUCCESS" not in state["outcome"]


def test_wrong_chat_does_not_receive_task_data():
    latest = message(0, "a2", URL)
    state = explain_chain(
        {**CHAT, "conversation_id": "other"}, task(latest), [latest],
        link(URL, True, {"status": "completed", "conclusion": "success"}))
    assert state["warning"] == "Aufgabe gehört nicht zum ausgewählten Chat"
    assert "SUCCESS" not in state["outcome"]


def test_missing_source_is_marked_as_unverifiable():
    latest = message(0, "a2", URL)
    state = explain_chain(CHAT, task(latest), [], link(URL, True))
    assert "nicht mehr enthalten" in state["source"]
    assert state["warning"]


def test_no_chat_is_explicit():
    state = explain_chain(None, None, [], None)
    assert state["source"] == "Kein Chat ausgewählt"
