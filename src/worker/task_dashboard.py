"""Pure presentation state for the local task monitor.

Classification DONE is *not* execution success. Only verified GitHub monitor
state can report a completed workflow. No network operations in this module.
"""
from __future__ import annotations

from worker.chat_task_classifier import canonical_pull_checks


ACTION_LABELS = {
    "WAIT_GITHUB_ACTIONS": "GitHub-Workflow",
    "REVIEW_COMMAND": "Befehl zur Prüfung",
    "USER_INPUT_REQUIRED": "Benutzereingabe",
    "CONTINUE_REQUIRED": "ChatGPT wartet auf die Fortsetzung",
    "NO_ACTION": "Keine weitere Aktion",
}


PULL_LABELS = {
    "success": "PR-Checks erfolgreich", "failure": "PR-Checks fehlgeschlagen",
    "pending": "PR-Checks werden überwacht", "missing": "Warte auf PR-Checks",
    "incomplete": "PR-Checkliste unvollständig", "unavailable": "PR-Abfrage fehlgeschlagen",
    "unknown": "PR-Checks beendet · Ergebnis offen",
    "paused": "PR-Überwachung pausiert",
}


def task_view(task: dict | None, link: dict | None, *, pull_result: dict | None = None) -> dict:
    """Return the primary message and one clear action for the selected task."""
    if task is None:
        return {
            "headline": "Noch keine Aufgabe erkannt",
            "description": "Wähle einen Chat. Neue abgeschlossene Antworten werden automatisch analysiert.",
            "workflow": "Kein GitHub-Run zugeordnet",
            "next_step": "Auf eine neue Antwort warten oder die letzte Antwort neu analysieren.",
            "button": "Kein Workflow zur Freigabe",
            "can_approve": False,
            "url": None,
        }

    status = task["status"]
    action = task["action"]
    title = task["title"] or ACTION_LABELS.get(action, "Antwort wird analysiert")
    result = {
        "headline": "",
        "description": title,
        "workflow": "Kein GitHub-Run erforderlich",
        "next_step": "Keine Aktion erforderlich.",
        "button": "Kein Workflow zur Freigabe",
        "can_approve": False,
        "url": None,
    }

    if status == "ERROR":
        result["headline"] = "Analyse fehlgeschlagen"
        result["next_step"] = "Fehlerdetails prüfen und über „Letzte Antwort neu analysieren“ erneut versuchen."
        result["workflow"] = "GitHub-Status nicht ermittelt"
        return result
    if status in {"QUEUED", "ANALYZING"}:
        result["headline"] = "Ollama analysiert die Antwort"
        result["next_step"] = "Analyse läuft. Es wurde noch kein Workflow gestartet."
        result["workflow"] = "GitHub-Status noch nicht ermittelt"
        return result
    if status == "STALE":
        result["headline"] = "Aufgabe veraltet"
        result["next_step"] = "Dieser Auftrag gehört nicht mehr zur aktuellen Chat-Antwort."
        result["workflow"] = "Keine aktuelle Zuordnung"
        return result
    if action != "WAIT_GITHUB_ACTIONS":
        result["headline"] = ACTION_LABELS.get(action, "Antwort analysiert")
        if action == "USER_INPUT_REQUIRED":
            result["next_step"] = task.get("required_input") or "Die benötigte Eingabe steht in der ChatGPT-Antwort."
            if task.get("suggested_next_step"):
                result["next_step"] += "\nAnschließend " + task["suggested_next_step"]
        elif action == "CONTINUE_REQUIRED":
            if title == "Dann weiter":
                result["headline"] = title
            result["next_step"] = task.get("suggested_next_step") or "Du kannst die Arbeit in ChatGPT fortsetzen."
        elif action == "REVIEW_COMMAND":
            result["next_step"] = "Befehl prüfen. Ausführung noch nicht verfügbar."
        return result

    result["headline"] = "GitHub-Workflow erkannt"
    if task.get("run_resolution") == "pull_request":
        checks = canonical_pull_checks(task.get("github_pull_checks_url"))
        result["headline"] = "PR-Checks abwarten"
        result["workflow"] = checks or "Pull Request erwähnt · Run-Link fehlt"
        result["next_step"] = ("PR-Checks prüfen." if checks else
                               "Für die Zuordnung fehlt der GitHub-Link zum Pull Request oder zum CI-Run.")
        if pull_result:
            state = pull_result["state"]
            result["next_step"] = {
                "pending": "Der Worker wartet auf den Abschluss der GitHub-Checks.",
                "missing": "GitHub hat für den aktuellen Commit noch keine Checks gemeldet.",
                "incomplete": "GitHub hat die Checkliste nur teilweise geliefert.",
                "unavailable": "Der Worker versucht die Abfrage erneut.",
                "success": "Die ausgewerteten Checks sind erfolgreich.",
                "failure": "Mindestens ein ausgewerteter Check ist fehlgeschlagen.",
                "unknown": "Die ausgewerteten Checks ergeben keine eindeutige Farbmeldung.",
                "paused": "Die Überwachung läuft für einen aktiven Chat mit eingeschalteter Autoantwort.",
            }[state]
            result["headline"] = PULL_LABELS[state]
        result["url"] = checks
        return result
    if not link:
        result["workflow"] = ("Mehrere mögliche GitHub-Runs" if task.get("run_resolution") == "ambiguous"
                              else "Kein belegbarer GitHub-Run zugeordnet")
        result["next_step"] = "Für die Überwachung wird ein eindeutiger GitHub-Actions-Run-Link benötigt."
        return result

    url = link["url"]
    result["url"] = url
    result["workflow"] = url
    run = link.get("run")
    approved = link.get("approved", False)

    if approved and run and run.get("status") == "completed":
        conclusion = (run.get("conclusion") or "unbekannt").upper()
        if conclusion == "SUCCESS":
            result["headline"] = "GitHub-Workflow erfolgreich"
        else:
            result["headline"] = "GitHub-Workflow abgeschlossen: " + conclusion
        result["workflow"] = url + "\nGitHub-Ergebnis: " + conclusion
        result["next_step"] = "GitHub-Ergebnis liegt vor. Keine weitere Freigabe nötig."
        result["button"] = "Bereits abgeschlossen: " + conclusion
    elif approved:
        if run and run.get("status") == "ERROR":
            result["headline"] = "GitHub-Abfrage fehlgeschlagen"
            result["next_step"] = ("Der Worker versucht die Abfrage später erneut."
                                   if run.get("active") else
                                   "Überwachung beendet. Details stehen in der Run-Übersicht.")
            result["workflow"] = url + "\nAPI-Fehler: " + (run.get("error") or "unbekannt")
        elif run and not run.get("active", True):
            result["headline"] = "GitHub-Überwachung pausiert"
            result["workflow"] = url + "\nGitHub-Status: " + run["status"]
            result["next_step"] = "Die Überwachung kann in der Run-Übersicht wieder gestartet werden."
        else:
            state = (run.get("status") if run else "PENDING")
            result["headline"] = "GitHub-Überwachung läuft"
            result["workflow"] = url + "\nGitHub-Status: " + state
            result["next_step"] = ("Der Worker prüft den Run automatisch."
                                   if task.get("run_resolution") == "direct_request"
                                   else "Der Worker prüft den freigegebenen Run lesend.")
        result["button"] = "Überwachung bereits freigegeben"
    else:
        result["headline"] = "GitHub-Run wartet auf Freigabe"
        result["next_step"] = "Prüfe den angezeigten Run und bestätige die Überwachung."
        result["button"] = "Diesen GitHub-Run überwachen"
        result["can_approve"] = True

    return result
