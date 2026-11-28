"""Explain the source of every local task decision without claiming unverified links.

The GUI must show which assistant answer led to Ollama's classification,
which exact prior assistant answer contained the chosen run URL, and whether
GitHub status is observed or merely proposed. No network or side effects.
"""
from __future__ import annotations

from worker.github_run_monitor import extract_run_urls
from worker.chat_tasks import identity


def _excerpt(value: str, limit: int = 165) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def explain_chain(chat: dict | None, task: dict | None,
                  messages: list[dict], link: dict | None) -> dict:
    if chat is None:
        return {
            "source": "Kein Chat ausgewählt",
            "analysis": "Keine Klassifikation vorhanden",
            "selection": "Kein GitHub-Run zugeordnet",
            "consent": "Keine Freigabe",
            "outcome": "Kein GitHub-Ergebnis",
            "warning": "",
        }
    title = chat.get("title") or f'Tab {chat["tab_id"]}'
    result = {
        "source": f'Brave-Chat: {title} (Tab {chat["tab_id"]})',
        "analysis": "Noch keine Klassifikation zu dieser Antwort",
        "selection": "Noch kein Run ermittelt",
        "consent": "Keine Freigabe",
        "outcome": "Kein GitHub-Ergebnis",
        "warning": "",
    }
    if task is None:
        return result
    if task["tab_id"] != chat["tab_id"] or task["conversation_id"] != chat["conversation_id"]:
        result["warning"] = "Aufgabe gehört nicht zum ausgewählten Chat"
        return result

    # The exact task ID incorporates both ChatGPT conversation and assistant
    # message ID/content hash. Never attribute a different turn's text to it.
    source = next((message for message in reversed(messages)
                   if message["role"] == "assistant" and
                   identity(chat["conversation_id"], message) == task["task_id"]), None)
    if source:
        result["source"] = (
            f'Brave-Chat: {title} / Antwort #{source["ordinal"] + 1}\n'
            f'ChatGPT schrieb: „{_excerpt(source["text"])}“')
    else:
        result["source"] = (
            f'Brave-Chat: {title}\n'
            "Quellantwort ist im aktuell synchronisierten Chat nicht mehr enthalten.")
        result["warning"] = "Quellantwort derzeit nicht überprüfbar"

    if task["status"] == "DONE":
        result["analysis"] = (
            f'Ollama ({task.get("model") or "Modell unbekannt"}) entschied: '
            f'{task["action"] or "Keine Aktion"}\n'
            f'Begründung: {_excerpt(task.get("reason") or "Keine Begründung", 240)}')
    elif task["status"] == "ERROR":
        result["analysis"] = "Ollama-Analyse fehlgeschlagen: " + (task.get("reason") or "unbekannt")
    else:
        result["analysis"] = "Ollama-Status: " + task["status"]

    if link is None:
        if task.get("github_run_url"):
            result["selection"] = (
                "Ollama schlug einen Run vor; keine verifizierte Task-zu-Run-Zuordnung.")
        else:
            result["selection"] = "Ollama hat keinen überprüfbaren GitHub-Run ausgewählt."
        return result

    url = link["url"]
    source_message = next((
        message for message in reversed(messages)
        if message["role"] == "assistant" and
        url in extract_run_urls(message["text"])
    ), None)
    if source_message:
        result["selection"] = (
            f'Aus Assistentenantwort #{source_message["ordinal"] + 1}: {url}')
    else:
        result["selection"] = url + "\nURL-Quellnachricht derzeit nicht im Chat-Snapshot."
        result["warning"] = "URL-Quellnachricht nicht überprüfbar"

    if link.get("approved"):
        result["consent"] = "Freigabe über GUI erteilt (nur lesende GitHub-Abfragen)"
    else:
        result["consent"] = "Noch keine Freigabe. GitHub wird für diese Zuordnung nicht abgefragt."

    run = link.get("run")
    if not link.get("approved"):
        result["outcome"] = "Kein durch diese Aufgabe bestätigtes GitHub-Ergebnis"
    elif run is None:
        result["outcome"] = "Freigabe vorhanden; noch keine GitHub-Abfrage gespeichert"
    elif run["status"] == "completed":
        result["outcome"] = "GitHub API: abgeschlossen / " + (run.get("conclusion") or "unbekannt").upper()
    elif run["status"] == "ERROR":
        result["outcome"] = "GitHub API: Fehler / " + (run.get("error") or "unbekannt")
    else:
        result["outcome"] = "GitHub API: " + run["status"]
    return result
