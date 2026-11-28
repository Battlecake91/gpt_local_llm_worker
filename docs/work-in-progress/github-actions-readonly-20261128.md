# GitHub Actions Read-Only Monitor (2026-11-28)

**Branch:** `feature/github-actions-readonly-monitor-20261128`  
**Basis:** `feature/ollama-task-classification-20261128` at `f31c0606c630e15a72ce439fa8ddd07f27fb0873`.

## Ziel und Scope
Nach erfolgreichem Brave→PySide6→Ollama-Livetest soll der Worker GitHub-Actions-Läufe **lesend** beobachten und deren Status in der GUI anzeigen. Nur ein Nutzer kann eine exakte GitHub-Run-URL aktivieren; `WAIT_GITHUB_ACTIONS` ist lediglich eine beratende Klassifikation, die **keine** Run-Auswahl automatisch autorisiert. Es gibt keinen Workflow-Dispatch, keine Repo-Modifikation, keine SSH-Ausführung und kein ChatGPT-Auto-Send.

## Implementierung
- `src/worker/github_run_monitor.py`: strikter Parser nur für `https://github.com/OWNER/REPO/actions/runs/NUMMER`. Keine Querystrings, Fragmente, Ports oder Redirects. Feste API-Abbildung auf `https://api.github.com/repos/OWNER/REPO/actions/runs/NUMMER`; nur `GET`. Modelltext oder freie API-URLs werden niemals angefragt. Etwa alle 45 Sekunden wird nur eine ausdrücklich hinzugefügte und noch aktive Run-URL abgefragt. Die Anfrage läuft auf einem Thread außerhalb der Qt-Hauptschleife. HTTP- und Schemafehler werden als `ERROR` statt als Abschluss gespeichert.
- SQLite-Tabelle `watched_github_runs`: URL, Status, Conclusion, Name, Prüfung, Retry-Termin, aktiver Zustand und Notifikationsstatus. Abgeschlossene Runs werden automatisch gestoppt und bleiben abrufbar. Nicht abgeschlossene manuell hinzugefügte Runs werden nach GUI-Neustart weiter überwacht. `GitHubRunMonitor.unwatch()` beendet gezielt die Auswahl.
- `src/worker/chat_sync_gui.py`: rechts URL-Eingabe mit `Run überwachen` und `Überwachung beenden`, Statusliste sowie Systemtray-Benachrichtigung beim Abschluss (falls unter Windows ein Tray verfügbar ist). Keine neuen Startdialoge. Persistierte Erweiterungs-ID und Bridge-Token bleiben unverändert.
- Optional `GITHUB_TOKEN` im **lokalen Prozessumfeld** für private Repositories/Rate-Limits. Ohne Token können öffentliche Runs abgefragt werden. Token wird nicht in SQLite oder Log geschrieben. GitHub-Aktionen sind mit dem Token auch dann ausschließlich lesend, selbst wenn dessen Berechtigungen weiter reichen.
- Die GitHub-Run-Auswahl ist derzeit manuell und nicht fest an eine bestimmte Chat-Konversation gekoppelt. Die Erkennung einer `WAIT_GITHUB_ACTIONS`-Aufgabe zeigt weiterhin nur eine Empfehlung. Chat-Rückmeldungen sind nicht Teil dieser Phase.

## Tests und Abnahme
- `tests/test_github_run_monitor.py`: `httpx.MockTransport` ohne echte GitHub-Abfragen, strikte URL-Prüfung, nur manuelle Aktivierung, GET, Poll-Intervall, Abschluss, Persistenz, 503-Fehler, inkonsistente API-Daten, Deaktivierung.
- GitHub Actions CI erweitert für den Branch.
- Windows-Abnahme ausstehend: Nach GUI-Neustart `py -m worker.chat_sync_gui`, eine tatsächliche URL `https://github.com/.../actions/runs/<id>` in der neuen GitHub-Sektion einfügen und `Run überwachen` klicken. Bei abgeschlossenen Runs wird `SUCCESS`/`FAILURE` und `Beendet` erwartet. Vorher bestehende aktive Chat-Sync- und Ollama-Funktionen müssen unverändert laufen.
- Da die Browser-Erweiterung nicht geändert wurde, ist kein Reload der Erweiterung erforderlich. Die persistente Pairingdatei wird weiterverwendet; keine neue Token-Eingabe im Normalfall.

## Nächste Schritte / bewusst ausgenommen
- Aufgaben `WAIT_GITHUB_ACTIONS` konkret einer Workflow-URL zuordnen und die von GitHub ermittelten Ergebnisse mit dem ursprünglichen Chatkontext verknüpfen.
- Bei Bedarf Anzeige von fehlgeschlagenen Job-Schritten durch zusätzliche **lesende** GitHub-Endpunkte.
- Nur mit eigener, gesonderter Freigabe später browserseitige Ergebnisrückgabe; niemals allein anhand einer LLM-Klassifikation.
- Kein Merge auf `main` ohne Freigabe.
