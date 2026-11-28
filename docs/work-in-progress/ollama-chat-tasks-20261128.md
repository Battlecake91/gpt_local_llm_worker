# Phase 2: Ollama-Taskklassifikation für aktive Chats

**Branch:** `feature/ollama-task-classification-20261128`  
**Ausgangsbasis:** `feature/active-chat-gui-20261128`, Live-Abnahme der Phase 1 durch Benutzer am 28.11.2026.

## Ziel
Die erfolgreiche Mehrtab-Synchronisierung bleibt erhalten. Python wertet **neu abgeschlossene** Assistentenantworten mit dem konfigurierten Ollama-Modell aus und zeigt daraus nur **vorgeschlagene Aufgaben** an. Das Modell erhält die synchronisierten Benutzerfragen und Assistentenantworten als Kontext, bis zu einer expliziten Kontextgrenze; es dürfen daraus keine realen Aktionen entstehen. Benutzer kann die letzte vorhandene Antwort explizit in der GUI analysieren.

## Implementiert
- `src/worker/chat_task_classifier.py`: Separater Ollama-Klassifikator, ProfileStore aus dem bisherigen Ollama-Teil wiederverwendet. JSON-Schema mit Aktionen `NO_ACTION`, `USER_INPUT_REQUIRED`, `WAIT_GITHUB_ACTIONS`, `REVIEW_COMMAND` und beschränkten Feldern `title`/`reason`. Temperatur 0, `think:false`, keine Befehlsausführung.
- Vollständige Assistentenantwort bis zu 90.000 Zeichen und vorheriger Verlauf bis insgesamt 90.000 Zeichen. Bei Überschreitung wird die Kontextkürzung sichtbar als `context_truncated` gekennzeichnet, nicht heimlich als vollständig ausgegeben. Bereits vom Browser nicht gelieferte DOM-Nachrichten sind nicht rekonstruierbar.
- `src/worker/chat_tasks.py`: Durable SQLite-Entscheidungen; `QUEUED`, `ANALYZING`, `DONE`, `ERROR`, `STALE` getrennt; `NO_ACTION` bleibt als echte protokollierte Entscheidung sichtbar. Exakte Chat-/Message-ID und SHA-256 koppeln Aufgaben an den Antwortstand. Eine Queue mit einem daemonisierten Klassifikator-Thread, keine gleichzeitige lokale Inferenz.
- Nur **aktive, noch offene** Chats. Vor jedem Auftrag und vor der Ergebnisübernahme wird erneut geprüft, ob letzte Antwort, Chat-ID und Antwort-Hash zusammenpassen. Geschlossene/gewechselte Chats liefern `STALE`, nie eine actionable Entscheidung.
- **Automatisch** nur neue abgeschlossene Antworten, nachdem für jeden Chat ein historischer Baseline-Turn beobachtet wurde. Historische letzte Antwort auf Wunsch via GUI-Knopf analysieren. Keine wiederholte Analyse identischer Snapshots, Restart bricht laufende Aufträge als sichtbaren Fehler ab, manuelle Wiederholung erlaubt.
- `src/worker/chat_sync_gui.py`: dritte Spalte für Entscheidungen inkl. Begründung/Modell/Status, manuelle Analyse pro Chat und Windows-Tray-Benachrichtigung für `USER_INPUT_REQUIRED` bzw. `REVIEW_COMMAND`. **Keine** Benachrichtigung für `NO_ACTION`; fehlende Systemtray-Unterstützung verhindert das Aufgabenprotokoll nicht.
- Bei `WAIT_GITHUB_ACTIONS` wird nur die Aufgabe beschrieben: Noch kein GitHub-API-Polling. Bei `REVIEW_COMMAND` wird nur die Aktion benannt: Keine SSH-Verbindung. Alle Eingaben und Modell-Ausgaben gelten als unvertrauenswürdig, keine Freigabe durch das Modell.

## Windows-Start / Abnahme
Im Repository:
```powershell
git fetch origin
git switch feature/ollama-task-classification-20261128
git pull --ff-only
py -m pip install -e ".[gui,test]"
py -m pytest -q tests/test_chat_tasks.py
py -m worker.chat_sync_gui --extension-id 'DEINE_TATSAECHLICHE_32_ZEICHEN_ID'
```
- GUI zuvor schließen, Port 8766 darf nicht doppelt belegt sein. Die bestehende Erweiterung `extension-active/` bleibt installiert und muss nicht neu geladen werden, weil hier nur Python-Code geändert wurde.
- Die GUI zeigt jetzt unten das aktive Ollama-Profil aus `%LOCALAPPDATA%\gpt-local-llm-worker\ollama-profiles.json`, dessen Name/Modell/URL und die Warteschlangenlänge. Dieselbe Konfiguration, die bereits mit `qwen3.5:4b` erfolgreich benutzt wurde, lässt sich verwenden. Fehlt sie, wird ein Konfigurationsfehler sichtbar; Datei zunächst erstellen, keine automatische Installation von Ollama.
- Nach GUI-Neustart das neue Sitzungstoken über `Bridge-Token kopieren` in das Erweiterungspopup übertragen. Bereits überwachte Chats können weiter verwendet werden, sobald Token stimmt.
- Zum sofortigen Test einen aktivierten Chat in PySide6 auswählen und `Letzte Antwort jetzt analysieren` drücken. Für den automatischen Test **eine neue abgeschlossene** Antwort generieren lassen. Deren Klassifikation soll als eigener Eintrag mit Titel, Aktion, Grund und Modell erscheinen.
- Zwei Chats parallel, `NO_ACTION`, Handlungsbedarf, Modell nicht erreichbar, Neustart, Antwort geändert und geschlossene Tabs prüfen. Echte Windows-Brave-/Ollama-Abnahme Phase 2 steht aus.

## Grenzen / TODO
- Der Phase-1-`complete`-Indikator basiert auf sichtbarem Stop-Button und zwei stabilen Snapshots. Die Klassifikation ist rein beratend. Vor aktiver Ausführung oder vollautomatischer Übertragung muss der Abschlusszustand strenger verifiziert werden.
- Die SQLite-Tabellen enthalten die von Phase 1 übernommenen Nachrichtentexte im Klartext und neue Aufgabenmetadaten; kein Cloud-Upload außerhalb des ausdrücklich konfigurierten Ollama-Endpunkts.
- Es gibt keine laufende GitHub-Überwachung, keine Browser-Rückmeldungen, keine Task-Approval-Funktion und keine SSH-Ausführung. Diese Phasen sind bewusst ausgenommen.
- UI verwendet eine offene GUI und Tray-Benachrichtigung, keinen bereits installierten Hintergrunddienst.
- Ein späterer PR gegen den Integrationsbranch ist nach Live-Abnahme sinnvoll, kein Merge auf `main` ohne ausdrückliche Freigabe.

## Prüfungen
- Test-Suite mit `httpx.MockTransport` ohne realen Ollama-Server: vollständiger Kontext, Schema-/Fehlerfälle, parallele Chats, keine Mehrfachverarbeitung, manual retry, Stale-Turn.
- CI unter `.github/workflows/tests.yml` für diesen Branch.
