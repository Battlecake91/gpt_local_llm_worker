# Nachvollziehbare Herkunftskette pro Aufgabe (28.11.2026)

**Branch:** `feature/task-provenance-flow-20261128`  
**Basis:** `feature/focused-workflow-dashboard-20261128` (11991aa168b8c0a56737948f164ffe87d3159ea8).

## Problem
Der Nutzer sieht inzwischen eine aufgeräumte GUI, versteht aber nach wie vor nicht, **welche Information auf welcher Quelle beruht**. Eine gefaltete Aufgabenliste beantwortet nicht: Welche ChatGPT-Antwort war die Ursache? Was hat Qwen wirklich entschieden? Woher stammt die Run-URL? Hat der Nutzer die GitHub-Abfrage autorisiert? Stammt `SUCCESS` von GitHub oder nur aus einem Modelltext?

## Lösung
Hauptansicht zeigt für genau die ausgewählte Task-ID eine **fünfstufige Provenienz-Kette** mit sichtbar begründeten Stationen (nicht hinter technischen Details versteckt):

1. **ChatGPT-Quelle**: Name und Tab-ID des Chats, Nachrichtenzähler/Ordinal und kurzer Originalausschnitt der exakt gehashten Assistentenantwort, die die Task-ID ausgelöst hat. Falls sie im aktuellen DOM-Snapshot fehlt: ausdrücklich „Quellantwort nicht mehr enthalten“, keine erfundene Wiedergabe.
2. **Ollama-Entscheidung**: tatsächliches Modell, Aktion und Modellbegründung separat von allem GitHub-Status. `DONE` wird nie als Workflow-Erfolg ausgegeben.
3. **GitHub-Run-Zuordnung**: exakt die gespeicherte URL, plus Nachrichtennummer der Assistentenantwort, in der die URL tatsächlich vorkam, auch bei älteren Nachrichten. Quelle nicht mehr vorhanden wird deutlich markiert.
4. **Freigabe**: Unterscheidung zwischen noch nicht genehmigter Task-Run-Verknüpfung und ausdrücklich per GUI erteilter, rein lesender Berechtigung.
5. **Tatsächliches Ergebnis**: Nur ein freigegebener, wirklich in der Monitor-Datenbank vorhandener GitHub-Run kann `GitHub API: abgeschlossen / SUCCESS` melden. Sonst noch kein Ergebnis, Abfrage läuft oder Fehler.

Unter der Herkunftskette bleibt **Was ist jetzt zu tun?** und darunter der direkte GitHub-Link mit der ausschließlich bei Bedarf sichtbaren Freigabe.

## Implementierung
- `src/worker/task_provenance.py` ist eine reine, deterministische Anzeigefunktion; sie greift nicht auf Netzwerk oder SSH zu.
- `src/worker/chat_sync_gui.py`: fünf klar beschriftete, im Hauptbereich sichtbare Stationen, auswählbarer Quelltext. Quelle wird nur auf exakten `identity(conversation_id, message)`-Match zurückgeführt.
- `tests/test_task_provenance.py` testet Hash-Quelle, mehrere Assistant-URLs, fehlende Quelle, fremde Konversation, nicht freigegebene Runs und echte GitHub-Ergebnisse.
- `tests/test_chat_gui_startup.py` validiert die sichtbaren Qt-Labels mit einem gefüllten Chat und einer realen Task-Zuordnung auf Linux und Windows.
- Keine Änderung an Browser-Erweiterung, GitHub-Polling-Intervallen, Konfiguration, Tokens oder SSH-/Sende-Rechten.

## Windows-Prüfung
```powershell
git fetch origin
git switch feature/task-provenance-flow-20261128
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```

Das echte Windows-Fenster ist weiterhin `Arbeitsübersicht 2.0`, nun mit dem prominent sichtbaren Abschnitt `WOHER KOMMT DIESER STATUS?` und den fünf nummerierten Stationen. Alte Klassifikationen bleiben einsehbar, aber nicht als scheinbar unabhängige Hauptinformationen.

## Grenzen
- Die zuletzt freigegebene ältere Workflow-Überwachung bleibt für denselben Chat separat als Historieneintrag sichtbar. Die eigentliche fünfteilige Kette bezieht sich bewusst nur auf die ausgewählte Task-ID; das wird nicht vermischt.
- Wenn ein Quellturn nicht mehr vom Browser synchronisiert wird, wird seine Quelle als nicht mehr überprüfbar benannt. Um historische Beweise dauerhaft zu erhalten, wäre eine gesonderte, datenschutzbewusste Persistenz nötig.
- Headless Qt und Mock-Tests ersetzen keinen visuellen Live-Test auf dem PC.
- Kein Merge auf `main`.
