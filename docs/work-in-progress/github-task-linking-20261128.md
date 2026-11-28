# GitHub-Workflow aus Chat-Aufgabe zuordnen (2026-11-28)

**Branch:** `feature/github-task-linking-20261128`  
**Basis:** `feature/github-actions-readonly-monitor-20261128` commit `02c5eb3c0e73288ae25d022a3fb19c877cb68347`.

## Ziel
Bei `WAIT_GITHUB_ACTIONS` den passenden GitHub-Actions-Run aus der **letzten abgeschlossenen Assistentenantwort** des exakt zugehörigen Chats erkennen, die Zuordnung dauerhaft speichern und **erst nach ausdrücklichem Klick** auf die Freigabe-Schaltfläche lesend beobachten. Die manuelle URL-Eingabe der vorherigen Phase bleibt bestehen. Keine Netzabfrage, solange nicht ausdrücklich freigegeben wurde.

## Umsetzung
- `src/worker/github_task_links.py`: `find_run_url()` erkennt ausschließlich exakte GitHub-Run-Links `https://github.com/OWNER/REPO/actions/runs/NUMMER`. Nur eine eindeutige URL erlaubt Vorschlag; bei mehrdeutigen, fehlenden oder mit Query-Parametern versehenen Links keine automatische Auswahl. Keine freie URL-Generierung durch das LLM, keine GitHub-API-Suche nach möglicherweise gemeinten Runs.
- `TaskRunLinks.propose()` prüft Aufgabe `DONE/WAIT_GITHUB_ACTIONS`, aktiven Chat, Tab-ID, Konversations-ID, abgeschlossene letzte Antwort und die mit SHA-256 und Message-ID gebildete Task-ID. Vorschlag wird in SQLite `task_github_runs` gespeichert, zunächst **ohne Netzwerkaufruf**.
- `TaskRunLinks.approve()` prüft beim ausdrücklichen Klick erneut die aktuelle, unveränderte Antwort, den Chat und die ausgewählte URL; dann und nur dann wird der bestehende `GitHubRunMonitor.watch()` aufgerufen. Zuordnung zu ursprünglicher Chat-Aufgabe bleibt gespeichert. Bei Chatwechsel/änderung: Freigabe abgelehnt.
- GUI: Ausgewählte Aufgabe zeigt vorgeschlagenen Run und Freigabestatus sowie den Button `Vorgeschlagenen Run überwachen`. Nach Freigabe erscheinen die bisherigen Github-Statusangaben und anschließend `SUCCESS`/`FAILURE` auch in der Aufgabe. Kein automatisches Senden an ChatGPT und kein SSH.
- Für bereits abgeschlossene historische Antworten gilt: Nur wenn die entsprechende Task-Zuordnung gespeichert ist und der Chat aktuell exakt diese Antwort zeigt, wird eine Zuordnung angeboten. Manuelle erneute Klassifikation ist möglich.
- `tests/test_github_task_links.py`: Offline-Regressionen für exakt eine URL, falsche Domain, Querystrings, Mehrdeutigkeit, bloße alte Links, keine Abfrage vor Freigabe, Zuordnung, Chatwechsel und abgeschlossenen Run.

## Betrieb / Abnahme
```powershell
git fetch origin
git switch feature/github-task-linking-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```
Bestehende Brave-Erweiterung, persistente Extension-ID und Entwicklungstoken weiterverwenden. Kein Reload und keine erneute Token-Eingabe.

Test: Eine aktive ChatGPT-Konversation muss in der **letzten abgeschlossenen Assistentenantwort** eine echte GitHub-Actions-Run-URL nennen; diese Antwort muss als `WAIT_GITHUB_ACTIONS` klassifiziert sein. Aufgabe auswählen, URL und `Vorgeschlagenen Run überwachen` prüfen, dann ausdrücklich klicken. Erst nach Klick soll der Run in der GitHub-Liste erscheinen. Abgeschlossene Runs erhalten die vorhandene Statusanzeige; keine ChatGPT-Rückmeldung.

## Grenzen
- Keine Zuordnung bei zwei verschiedenen Run-URLs in derselben Antwort, auch wenn eine davon möglicherweise gemeint ist. Das ist Absicht.
- Keine Rückverfolgung zu älteren Chatturns, falls die letzte Antwort selbst keinen Link nennt. Wenn ein Run nur namentlich genannt wird, wäre eine gesonderte, später freizugebende GitHub-Repo-/Workflow-Suche erforderlich.
- Das Modell kann `WAIT_GITHUB_ACTIONS` immer noch falsch klassifizieren; die URL-Auswahl selbst erfolgt deterministisch, und GitHub-GETs benötigen menschliche Freigabe.
- Keine automatischen Freigaben, keine SSH-Aktionen, keine Browser-Rückmeldungen und kein Merge nach `main`.
