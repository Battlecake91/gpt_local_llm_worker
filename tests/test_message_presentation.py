"""Status labels must never conflate model classification with remote GitHub results."""
from worker.message_presentation import message_status


USER = {"role": "user", "complete": True}
ASSISTANT = {"role": "assistant", "complete": True}
TASK = {"status": "DONE", "action": "WAIT_GITHUB_ACTIONS"}


def test_plain_user_and_pending_labels():
    assert message_status(USER, None, None) == "Deine Nachricht"
    assert message_status(ASSISTANT, None, None) == "Nicht analysiert"
    assert message_status({**ASSISTANT, "complete": False}, TASK, None) == "Antwort wird geschrieben"


def test_classification_done_does_not_claim_github_success():
    assert message_status(ASSISTANT, TASK, None) == "GitHub-Run nicht zugeordnet"
    assert message_status(ASSISTANT, TASK,
                          {"approved": False, "run": None}) == "GitHub: Freigabe erforderlich"
    assert message_status(ASSISTANT, TASK,
                          {"approved": True, "run": {"status": "in_progress"}}) == "GitHub: läuft"


def test_actual_github_outcomes_are_distinct():
    for conclusion, expected in [
        ("success", "GitHub: erfolgreich"),
        ("failure", "GitHub: fehlgeschlagen"),
        ("cancelled", "GitHub: abgebrochen"),
    ]:
        assert message_status(ASSISTANT, TASK, {
            "approved": True,
            "run": {"status": "completed", "conclusion": conclusion},
        }) == expected


def test_model_errors_and_non_github_actions():
    assert message_status(ASSISTANT, {**TASK, "status": "ERROR"}, None) == "Analysefehler"
    assert message_status(ASSISTANT, {**TASK, "action": "NO_ACTION"}, None) == "Keine Folgeaktion"
    assert message_status(ASSISTANT, {**TASK, "action": "USER_INPUT_REQUIRED"}, None) == "Eingabe erforderlich"
    assert message_status(ASSISTANT, {**TASK, "action": "REVIEW_COMMAND"}, None) == "Befehl zur Prüfung"
