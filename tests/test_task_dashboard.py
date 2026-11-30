"""User-facing state must distinguish Ollama inference from real GitHub work."""
from worker.task_dashboard import task_view


def task(**updates):
    data = {
        "status": "DONE", "action": "WAIT_GITHUB_ACTIONS",
        "title": "GitHub CI prüfen", "reason": "Workflow gestartet",
    }
    data.update(updates)
    return data


def link(approved, status=None, conclusion=None, error=""):
    return {
        "url": "https://github.com/Battlecake91/gpt_local_llm_worker/actions/runs/123",
        "approved": approved,
        "run": ({"status": status, "conclusion": conclusion, "error": error}
                if status else None)
    }


def test_no_task_is_informative_without_fake_success():
    state = task_view(None, None)
    assert state["headline"] == "Noch keine Aufgabe erkannt"
    assert not state["can_approve"]


def test_pr_checks_have_an_open_link_without_run_approval():
    state = task_view(task(run_resolution="pull_request",
                           github_pull_checks_url="https://github.com/acme/heating/pull/8"), None)
    assert state["headline"] == "PR-Checks abwarten"
    assert state["url"] == "https://github.com/acme/heating/pull/8/checks"
    assert not state["can_approve"]
    assert task_view(task(run_resolution="pull_request"), link(True, "completed", "success"))["headline"] == (
        "PR-Checks abwarten"
    )


def test_done_classification_does_not_mean_success():
    state = task_view(task(), None)
    assert state["headline"] == "GitHub-Workflow erkannt"
    assert "Kein belegbarer" in state["workflow"]
    assert not state["can_approve"]


def test_proposed_run_requires_approval():
    state = task_view(task(), link(False))
    assert "wartet auf Freigabe" in state["headline"]
    assert state["can_approve"]


def test_approved_pending_run_is_not_finished():
    state = task_view(task(), link(True, "in_progress"))
    assert "läuft" in state["headline"]
    assert not state["can_approve"]


def test_verified_success_is_a_finished_run_not_ollama_done():
    state = task_view(task(), link(True, "completed", "success"))
    assert state["headline"] == "GitHub-Workflow erfolgreich"
    assert "SUCCESS" in state["workflow"]
    assert not state["can_approve"]
    assert "Keine weitere Freigabe" in state["next_step"]


def test_verified_failure_is_not_marked_successful():
    state = task_view(task(), link(True, "completed", "failure"))
    assert "FAILURE" in state["headline"]
    assert not state["can_approve"]


def test_model_error_and_user_action_do_not_grant_github():
    error = task_view(task(status="ERROR"), link(False))
    action = task_view(task(action="USER_INPUT_REQUIRED"), link(False))
    assert not error["can_approve"] and not action["can_approve"]


def test_monitor_error_is_diagnostic_not_success():
    state = task_view(task(), link(True, "ERROR", error="github_request_failed"))
    assert "fehlgeschlagen" in state["headline"]
    assert "github_request_failed" in state["workflow"]
    assert not state["can_approve"]
