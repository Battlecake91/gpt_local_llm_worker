# Fokussierte Arbeitsübersicht 2.0 (28.11.2026)

**Branch:** `feature/focused-workflow-dashboard-20261128`  
**Basis:** `feature/task-status-clarity-20261128` HEAD `b83a036be62a5940f12b6306ce94ff56eff42de7`.

## Nutzerbefund
Trotz mehrerer Updates bleibt die Oberfläche praktisch unverständlich. Der Benutzer möchte die GitHub-Actions-Integration **ausdrücklich behalten** und erwartet, sofort zu erkennen, was vom Chat erkannt wurde, ob noch eine Freigabe benötigt wird und ob der Workflow bereits fertig ist. Der vorige Chatverlauf enthält Windows-Screenshot mit mehreren aktiven Chat-Tabs, laufendem Ollama und bereits erfolgreich überwachten GitHub-Run `46179364959`.

## Tatsächliche Ursachen
- `chat_tasks.status=DONE` bezeichnet nur abgeschlossene **LLM-Klassifikation**, nicht den GitHub-Status. Für normale Benutzer irreführend.
- Historische Aufgaben, sämtliche internen Klassifikationscodes, eine separate GitHub-Run-Liste und manuelle URL-Eingabe konkurrierten visuell miteinander.
- Deaktivierte GitHub-Buttons wurden auch nach `SUCCESS` weiterhin angezeigt; ein Benutzer erkennt dadurch nicht, welche Aktion tatsächlich benötigt wird.
- Voriger UI-Branch hatte gegenüber dem Original nur marginale strukturelle Änderungen, keine inhaltlich geführte Übersicht.

## Diese Änderung
- Neuer sichtbarer Fenstertitel **Arbeitsübersicht 2.0**, damit ein tatsächlich aktualisierter Branch sofort eindeutig erkennbar ist.
- Pro ausgewähltem Chat zentral nur **aktueller Arbeitsvorgang**, **nächster Schritt** und **GitHub-Actions-Status**, statt ausgedehnter technischer Klassifikationsdetails.
- `src/worker/task_dashboard.py`: reine, separat getestete Ableitung der Anzeige aus der letzten Ollama-Task und dem **tatsächlich überwachten** GitHub-Run. `DONE` wird nicht als Erfolg ausgegeben. Eindeutige Zustände: kein Auftrag, Analyse läuft, Link fehlt, Freigabe erforderlich, Überwachung aktiv, GitHub-API-Fehler, Erfolg, Fehler.
- Die Freigabeschaltfläche ist **nur sichtbar**, wenn ein zugeordneter, noch nicht freigegebener und nicht bereits als beendet bekannter Run vorliegt.
- Ein separater Klick **Run auf GitHub öffnen** wird ausschließlich für einen in `task_github_runs` bekannten und erneut auf das zulässige URL-Muster geprüften Run angeboten.
- Technische Ollama-/Bridge-Diagnosen, gesamte Chat-Historie, ältere Aufgaben und manuelle GitHub-Run-Eingabe bleiben erhalten, sind aber standardmäßig zugeklappt.
- Kein SSH, keine Browser-Auto-Nachricht, keine neue GitHub-Autorisierung, keine Datenbankmigration; bestehende Freigaben und der lokale SQLite-Datenbestand bleiben unangetastet.

## Validierung
- `tests/test_task_dashboard.py`: Einheitentests für die Benutzerzustände und die Trennung zwischen LLM-Analyse und GitHub-Ergebnis.
- `tests/test_chat_gui_startup.py`: echter Qt-Offscreen-Windows-/Linux-Test prüft neue Statusanzeige und Freigabe-/GitHub-Öffnen-Schaltflächen beim Start mit vorhandener Aufgabe.
- Testlauf in GitHub Actions auf Feature-Branch; echte Live-Abnahme mit Benutzer-Datenbank noch offen.

## Windows installieren
GUI schließen, im bereits ausgecheckten Projekt:
```powershell
git fetch origin
git switch feature/focused-workflow-dashboard-20261128
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```
**Sichtbare Versionskontrolle:** Im Titel des geöffneten Fensters muss `Arbeitsübersicht 2.0` stehen. Steht es dort nicht, läuft noch der alte Python-Prozess, ein anderer Checkout oder ein veralteter Installationspfad. Bei bereits erfolgtem GitHub-`SUCCESS` ist keine zusätzliche Freigabe nötig.

## Grenzen
- Bestehende ältere Ollama-Klassifikationen werden nicht automatisch erneut ausgeführt; die unveränderte Historie bleibt einsehbar.
- Der Worker übermittelt GitHub-Ergebnisse weiterhin nicht automatisch in den ursprünglichen ChatGPT-Chat. Das ist getrennte zukünftige Arbeit.
- Keine Behauptung über interaktive Windows-Anmutung allein aus Headless-Qt-Tests, kein Merge nach `main`.

## Weiterführung des GitHub-Workflows bei neuen Chatnachrichten
- In der Arbeitsübersicht gehört ein `WAIT_GITHUB_ACTIONS`-Run zur konkreten Ollama-Task-ID, nicht zu jeder späteren Antwort desselben Chats.
- Damit der Nutzer einen erfolgreichen Run nach der nächsten Nachricht nicht verliert, wird der **zuletzt explizit freigegebene** Run derselben Konversations-ID separat als „Zuletzt überwachter GitHub-Run“ angezeigt, sofern die aktuelle Aufgabe keinen eigenen Run hat.
- Abfrage liest nur die persistierte `task_github_runs`-Zuordnung und den bestehenden Monitorstatus. Keine neue GitHub-Netzabfrage und keine selbstständige Freigabe.
- Kein Aufblasen der Hauptansicht um die gesamte alte Aufgabenliste; nur ein historischer, belegter Run.
- Regression prüft: Fremde Konversations-ID darf diesen Run nicht übernehmen.
