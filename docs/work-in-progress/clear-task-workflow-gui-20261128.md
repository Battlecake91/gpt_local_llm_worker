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
