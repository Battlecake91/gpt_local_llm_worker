"""Human-readable, source-grounded statuses for the chat message list."""
from __future__ import annotations


def message_status(message: dict, task: dict | None, run_link: dict | None, *, generating: bool = True) -> str:
    if message["role"] == "user":
        return "Deine Nachricht"
    if not message["complete"]:
        return "Antwort wird geschrieben" if generating else "Abschluss unbestätigt"
    if task is None:
        return "Nicht analysiert"
    if task["status"] == "ERROR":
        return "Analysefehler"
    if task["status"] in {"QUEUED", "ANALYZING"}:
        return "Analyse läuft"
    if task["status"] == "STALE":
        return "Veraltete Analyse"
    if task["status"] != "DONE":
        return "Analyse: " + task["status"]
    if task["action"] != "WAIT_GITHUB_ACTIONS":
        return {
            "NO_ACTION": "Keine Folgeaktion",
            "USER_INPUT_REQUIRED": "Eingabe erforderlich",
            "CONTINUE_REQUIRED": "Fortsetzung möglich",
            "REVIEW_COMMAND": "Befehl zur Prüfung",
        }.get(task["action"], "Analysiert")
    if task.get("run_resolution") == "pull_request":
        return "PR-Checks abwarten"
    if run_link is None:
        return "GitHub-Run nicht zugeordnet"
    if not run_link["approved"]:
        return "GitHub: Freigabe erforderlich"
    run = run_link["run"]
    if run is None:
        return "GitHub: Status wird geprüft"
    if run["status"] == "completed":
        conclusion = (run.get("conclusion") or "unbekannt").lower()
        return {
            "success": "GitHub: erfolgreich",
            "failure": "GitHub: fehlgeschlagen",
            "cancelled": "GitHub: abgebrochen",
        }.get(conclusion, "GitHub: " + conclusion)
    if run["status"] == "ERROR":
        return "GitHub: Abfragefehler"
    if not run.get("active", True):
        return "GitHub: pausiert"
    return "GitHub: läuft"
