# Aufgabenorientierte GUI und Markdown-Run-URL-Fix (2026-11-28)

**Branch:** `feature/clear-task-workflow-gui-20261128`  
**Basis:** `feature/ollama-github-run-selection-20261128` at `5636634b022f4056668b8bc49ae21a51d9ca31cf`.

## Live-Befund / Ursache
Der Benutzer meldet unübersichtliche drei gleichrangige Spalten (Chats, alle Nachrichten, alle Aufgaben) ohne klare Beziehung; Benutzerbeispiel: `DONE/WAIT_GITHUB_ACTIONS`, aber `github_run_url` leer und `GitHub-Run-URL vom Modell nicht belegt`. Im zuvor übertragenen Ergebnis lieferte Ollama einen Link in **Markdown-Syntax** (`[https://...](https://...)`) statt der erwarteten nackten URL. Bisher prüfte `chat_task_classifier.py` nur exakte String-Mitgliedschaft in den kanonischen URL-Kandidaten und verwarf daher die Auswahl.

## Änderungen
- `normalize_model_run_url()` akzeptiert nackte Links, Markdown-Link-Syntax und einfache Backtick-Links; extrahiert nur den tatsächlichen Zielwert, validiert den HTTPS-GitHub-Run-Pfad und verlangt **exakte Mitgliedschaft** im aus Assistentenantworten extrahierten Kandidatensatz. Halluzinationen, andere Domains, Querystrings und von der Liste abweichende URLs bleiben verboten. Nur die fehlerhafte Linkformatierung wird behandelt. Andere Task-Klassifikation bleibt erhalten.
- `src/worker/chat_sync_gui.py` ersetzt bisherige Dreispaltenansicht durch ein Zweibereichslayout mit ausgewähltem **Chat links** und rechts einer **zusammenhängenden Aufgabe**: übersichtlicher aktueller Vorgang, nur Aufgaben des gewählten Chats, direkt zugehörige GitHub-Run-URL mit Freigabeschaltfläche und aktuellem Ergebnis. Bereits existierendes Monitoring und manuelles Abwählen bleiben erhalten.
- Technische Ollama-Rohdetails, vollständiger Chattext und manuelle GitHub-Run-Eingabe bleiben in einklappbaren Abschnitten erhalten; standardmäßig zugeklappt, damit der unmittelbare Vorgang sichtbar bleibt.
- Klarer Ablauf im Header: `CHAT → AUFGABE → GITHUB-RUN → ERGEBNIS`. Keine Änderungen an Bridge-Token, Erweiterungs-ID, Ports, SSH-Rechten oder Browser-Sendeverhalten.
- Zusätzliche Offline-Tests in `tests/test_ollama_github_run_selection.py`: Markdown-URL normalisieren; Backticks; Markdown-Link mit erdachtem Run ablehnen.
- GitHub CI auf Feature-Branch eingeschaltet.

## Windows-Abnahme / Kontrolle
```powershell
git fetch origin
git switch feature/clear-task-workflow-gui-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```
Bei bereits vorhandenem `DONE/WAIT_GITHUB_ACTIONS` mit verworfener URL die **letzte Antwort neu analysieren**; bestehende historische Klassifikationen werden nicht rückwirkend geändert. Link unter GitHub-Workflow kontrollieren, **Diesen Workflow überwachen** auswählen; danach muss `SUCCESS` oder `FAILURE` am selben Vorgang erscheinen. Die GitHub-API-Abfrage bleibt zustimmungspflichtig. GUI-Darstellung und echte Qwen-Ergebnisse müssen unter Windows live abgenommen werden.

## Grenzen
- Das Modell kann immer noch falsche Entscheidungen treffen; mehrere unterschiedlich gemeinte Links bleiben ohne automatische Freigabe.
- Die GUI ist ohne Windows-/Qt-Laufzeittest nicht abschließend visuell validiert. Kein Merge auf `main`.

## CI-Regressionsbefund und Schutz gegen Thread-Race
- Bei einem vollständigen CI-Lauf trat ein bereits zuvor sporadisch beobachteter Fehler auf: Der Ollama-Klassifikator arbeitete nach `ChatTaskEngine.shutdown()` noch kurz weiter und berührte eine durch `TemporaryDirectory` schon gelöschte SQLite-Datenbank. Fehler `Directory not empty` oder `no such table: chats`.
- `ChatTaskEngine.shutdown()` wartet jetzt begrenzt (maximal zwei Sekunden) auf den laufenden Worker. Im regulären Qt-Prozess bleibt längere Ollama-Inferenz daemonisiert, der Benutzer muss beim Schließen nicht auf den HTTP-Timeout warten.
- CI kompiliert `src/worker` explizit, auch wenn der Qt-GUI-Entrypoint mangels PySide6 in der Linux-CI nicht importiert/gestartet wird.
- **Live-/visuelle Windows-Qt-Abnahme ausstehend.** Das CLI-Update wechselt bewusst in den neuen Feature-Branch; bisherige Branches bleiben unangetastet.

## Hotfix: Fenster erscheint auf Windows nicht, Ctrl+C wirkungslos
- Benutzer bestätigt: Nach Umschalten auf die neue Zweispalten-GUI erschien kein sichtbares Fenster, `Ctrl+C` im Startterminal konnte den Prozess nicht abbrechen. Der genaue lokale Stack-Trace ist nicht verfügbar, daher ist die Ursache nicht abschließend bewiesen.
- Sofortmaßnahme: Hängende Prozesse mit PowerShell per WMI-`CommandLine -match 'worker\\.chat_sync_gui'` identifizieren und gezielt `Stop-Process -Id ... -Force`; nicht alle Python-Prozesse pauschal beenden.
- Neue **echte** Qt-Smoke-Tests `tests/test_chat_gui_startup.py`: `QApplication`/Window mit vorgefüllter SQLite-Datenbank, Chat und Klassifikation unter `QT_QPA_PLATFORM=offscreen` starten; sichtbares `chatTasksWindow`, selektierter Chat und Aufgabe sowie aufklappbarer Verlauf werden geprüft.
- GitHub CI installiert `.[test,gui]`, erforderliche Linux-EGL/OpenGL/XKB-Bibliotheken und testet zusätzlich auf `windows-latest`.
- Vermuteter Performance-Blockierer beim Start: `Window.__init__` führte `refresh()` **vor** `window.show()` aus; `render_messages()` baute bei jedem Refresh den gesamten Chatverlauf als `QTextEdit`-Dokument auf, selbst bei eingeklappter Ansicht. Auf umfangreichen Gesprächen kann das die GUI und Python-Signalverarbeitung blockieren.
- Korrektur: Initiales Laden erst mit `QTimer.singleShot(0, self.refresh)`, vollständiger Chattext nur bei aufklappbarer aktiver Ansicht laden. SQLite-Chatkontext für `WAIT_GITHUB_ACTIONS` nur einmal für die tatsächlich aktuelle Aufgabe prüfen, nicht wiederholt für jede historische Klassifikation.
- `SIGINT`-Handler plus regelmäßiger kleiner Qt-Timer, damit `Ctrl+C` im Konsolenbetrieb das Eventloop-Ende anstoßen kann.
- Keine API-/SSH-/Browser-Sendeänderung; lokale GUI bleibt weiterhin manuell freigegeben.
- Unklar bis Live-Abnahme: Auflösung des konkreten Windows-Hängers auf der tatsächlichen Nutzer-Datenbank. Headless-Qt-Smoketests sichern bekannte Initialisierungspfade ab, ersetzen keinen interaktiven Windows-Livetest.
