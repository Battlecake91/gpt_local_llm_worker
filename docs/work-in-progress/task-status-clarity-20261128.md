# UI-Abnahme: Status und Aufgabenhistorie (28.11.2026)

**Branch:** `feature/task-status-clarity-20261128`  
**Basis:** `feature/clear-task-workflow-gui-20261128` HEAD `de904d6dded475020b0649577ec9d0d34d4ef9d3`

## Befund
Echter Windows-Screenshot bestätigt: fünf aktive Brave-Chats, lokaler Ollama-Profilstatus `qwen3.5:4b`, ausgewählter Chat „Test durchführen“, ein zugeordneter GitHub-Run `46179364959` mit `SUCCESS` und `Beendet`. Die Kommunikation, Modellentscheidung, Zuordnung und lesende GitHub-Überwachung funktionieren für diesen Fall.

**UX-Problem:** Viele historische Klassifikationen für denselben Chat waren als gleichwertige Liste sichtbar. Interner Zustand `DONE` bezeichnet nur die **abgeschlossene Klassifikation**, nicht den GitHub-Workflow. Zusätzlich bot die GUI auch für einen als `completed` bekannten Run den nicht mehr sinnvollen Knopf „Diesen Workflow überwachen“ an. Die erweiterte manuelle Überwachung war im Screenshot aufgeklappt, sodass technisch zweitrangige Eingabefelder viel Platz einnahmen.

## Änderungen
- GUI zeigt standardmäßig nur die **neueste Klassifikation** im Kontext des ausgewählten Chats. Historie bleibt gespeichert und erscheint unter `Ältere Aufgaben dieses Chats anzeigen` nur nach Bedarf. Kein Datenbankverlust, kein Löschen historischer Aufgaben.
- Ein bei GitHub bereits abgeschlossen und lokal gespeicherter Run zeigt den Abschlussstatus am zugehörigen Vorgang; statt einer wiederholten Freigabe steht `Workflow bereits abgeschlossen: SUCCESS/FAILURE/...`. Der Button ist deaktiviert. Die Überwachung wird nicht erneut angestoßen.
- `tests/test_chat_gui_startup.py`: realer offscreen Qt-Start mit alter und neuer Klassifikation; bei Erststart nur neueste Aufgabe sichtbar, Historie lässt sich auf- und zuklappen. Test läuft über GitHub Actions Linux und Windows.
- Keine Änderungen an Browser-Erweiterung, Bridge-Auth, Ollama-Prompt, GitHub-API-Status, SSH oder automatischer Chat-Nachricht.

## Betrieb
```powershell
git fetch origin
git switch feature/task-status-clarity-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```

## Grenzen
- Der Screenshot ist eine **Live-Abnahme auf dem vorherigen Branch**; die neue Historienansicht wurde noch nicht interaktiv beim Benutzer getestet.
- Ältere Einträge werden absichtlich nicht automatisch gelöscht oder zusammengeführt. `DONE` bleibt als technischer Klassifikationszustand in den aufklappbaren Ollama-Details vorhanden.
- Kein Merge nach `main`.
