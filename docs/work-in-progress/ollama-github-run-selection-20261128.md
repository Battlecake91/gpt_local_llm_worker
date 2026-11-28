# Ollama erkennt und wählt GitHub Actions-Run aus Chatkontext (2026-11-28)

**Branch:** `feature/ollama-github-run-selection-20261128`  
**Basis:** `feature/github-task-linking-20261128` commit `98b382a396912f743046feb23cabbcbe617981f4`.

## Ziel
Der Benutzer will nicht selbst eine URL eintragen oder auf einen Link in der letzten ChatGPT-Antwort angewiesen sein. Die Ollama-Klassifikation soll bei `WAIT_GITHUB_ACTIONS` **den zum nächsten Arbeitsschritt gehörenden Workflow-Run-Link** aus dem synchronisierten Chatkontext auswählen. Vorherige Assistentenantworten dürfen berücksichtigt werden. Bei Ambiguität bleibt die Auswahl leer. Weiterhin keine automatische Poll-Freigabe.

## Implementiert
- `src/worker/github_run_monitor.py`: zentraler rein lokaler `extract_run_urls(text)`-Parser. Kandidaten sind ausschließlich exakt validierte `https://github.com/OWNER/REPO/actions/runs/RUN_ID`-URLs. Keine fremden Domains, Querystrings, anderen Pfade oder frei geratenen Run-IDs.
- `src/worker/chat_task_classifier.py`: Vor dem einen bestehenden Ollama-`/api/chat`-Aufruf werden Kandidaten aus den **Assistentenantworten des synchronisierten Kontextes** bestimmt. Ein neues, explizites JSON-Feld `github_run_url` ist nur für `WAIT_GITHUB_ACTIONS` zulässig und muss exakt in dieser Kandidatenliste stehen. Das Modell bekommt die Kandidaten und darf anhand des Benutzerwunsches und der letzten Antwort den passenden früheren Run wählen. Bei nicht eindeutigem Ziel `null`. Keine zweite Inferenz nötig.
- `src/worker/chat_tasks.py`: SQLite-Migration für `chat_tasks.github_run_url`; der gewählte Link wird mit der Klassifikation gespeichert, beim Retry zurückgesetzt. Ältere Datenbanken bleiben kompatibel.
- `src/worker/github_task_links.py`: `TaskRunLinks.propose()` bevorzugt den von Ollama ausgewählten und erneut gegen tatsächlich vorhandene Assistentenantworten validierten Link. Ohne Modellvorschlag bleibt die konservative Bestandsfunktion: eine eindeutige URL in der letzten Antwort. `approve()` kontrolliert beim Benutzerklick erneut Chat-ID, unveränderte Antwort und Existenz der URL im Assistentenverlauf. Der bekannte Monitor startet **erst nach manueller Freigabe** in der GUI.
- UI unverändert: Vorschlag im Aufgabenbereich anzeigen, dann `Vorgeschlagenen Run überwachen` klicken. Keine neue Tokenabfrage, keine weitere Erweiterungsinstallation, keine automatischen Chat-Nachrichten, kein SSH.
- `tests/test_ollama_github_run_selection.py`: mehrere Kandidaten und Bezug auf frühere Antwort, Halluzination, nur Benutzerlink, nicht-WAIT mit URL, SQLite-Migration, Vorschlag ohne Netzwerk und Freigabe. `tests/test_chat_tasks.py`-Mocks an Feld `github_run_url` angepasst.

## Windows-Prüfung
```powershell
git fetch origin
git switch feature/ollama-github-run-selection-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```
In einem aktivierten Chat zuerst eine Antwort mit einem oder mehreren GitHub-Actions-Run-Links erzeugen und dann in einer neuen letzten Antwort etwa sagen: „Bitte überwache den zuerst genannten Run und warte auf den Abschluss.“ Ollama sollte `WAIT_GITHUB_ACTIONS` und den zuvor genannten URL-Kandidaten zuordnen. Der Link wird in der Task-GUI als **Vorschlag** angezeigt. Erst nach Freigabe per Knopf beginnen echte GitHub-Abfragen.

## Grenzen und weitere Schritte
- Keine Live-Modellgarantie aus Mock-Tests. Mit echtem `qwen3.5:4b` unter Windows erneut prüfen.
- Nur im derzeit synchronisierten DOM-Chatkontext vorhandene URLs, derzeit maximal 32 Kandidaten. Wird ein alter Turn vom Browser nicht mehr geliefert, kann der Worker ihn nicht als Beleg heranziehen.
- URLs ausschließlich aus Assistentenantworten, nicht aus Benutzerzitaten. Links ohne konkrete Run-ID können noch nicht aufgelöst werden.
- URL-Auswahl ist eine **LLM-Vermutung**, die in der GUI zur Prüfung erscheint und keinen automatischen Netzwerkzugriff freigibt.
- Vor späteren automatischen Aktionen: Sicherheits- und Abschlussprüfung stärker absichern. Keine automatischen GitHub-Befehle und keine ChatGPT-Rückmeldungen.

## Folgefehler: „Da passiert nix in der GUI“ (2026-11-28)
- Live-Rückmeldung des Benutzers: Trotz aktualisierter Ollama-Run-Auswahl erscheint kein Vorschlag. Ohne lokalen DB-/GUI-Log sind mehrere Ursachen möglich, nicht als definitiv behoben deklarieren.
- **Korrigiert:** Ollama-JSON-Schema für `github_run_url` benutzt bisher `anyOf` plus dynamische `enum`-Liste. Vereinfacht auf `{"type":["string","null"]}`, damit die strukturierte Ollama-Ausgabe breiter kompatibel ist. Der Worker prüft weiterhin exakt, ob eine nichtleere URL in den Kandidaten der Assistentenantworten vorkommt. Es wurde keine Sicherheitsgrenze gelockert.
- **Korrigiert:** `ChatTaskEngine.tick()` hatte beim erstmaligen Beobachten einer neuen Chatkonversation den ersten vollständig gewordenen Antwortturn grundsätzlich als historischen Baseline-Turn gespeichert, selbst wenn zuvor die Generierung beobachtet wurde. Neue `generating_seen`-Zustandsverfolgung erkennt nun diesen Fall und startet die Analyse automatisch beim Abschluss.
- **Diagnostik in der GUI:** Unter der Chatliste erscheinen Status und Aktion der letzten Assistentenantwort, ggf. der Ollama-Run, die Zahl tatsächlich erkannter GitHub-Run-Links im synchronisierten Chat und die Fehlerursache bei `ERROR`. Im Aufgaben-Detail wird `Ollama GitHub-Run` angezeigt. Die Diagnose wird *nach* dem Lesen der Aufgabenliste aktualisiert, damit Statuswechsel erkennbar sind. Keine Popups, kein neuer Token, keine eigenständigen GitHub-Abfragen.
- Offline-Regressionstest ergänzt: Chat beim ersten Sichtkontakt in `generating=True`, anschließend vollständig → exakt eine automatische Klassifikation.
- **Manuelle Abnahme:** `git pull --ff-only` auf dem genannten Branch, GUI neu starten, beim ausgewählten Chat Diagnose lesen. Wenn die letzte Antwort nur historisch ist, explizit `Letzte Antwort jetzt analysieren` klicken. Nach `DONE / WAIT_GITHUB_ACTIONS` mit gefundener URL muss ein Vorschlag erscheinen. Bei `DONE / USER_INPUT_REQUIRED`, `ERROR` oder `GitHub-Run-Links im Chat: 0` ist die Diagnose ausschlaggebend. Tatsächliche Windows-/Ollama-Live-Verifikation steht weiterhin aus.

## Live-Fehler: `ERROR / unverified_github_run_url`
- Benutzer meldete `Status ERROR`, `Begründung unverified_github_run_url`, kein Modell, kein Vorschlag. Das bedeutet: Modellantwort hatte ein `github_run_url`-Feld, das **nicht exakt als zulässiger Kandidat** aus den synchronisierten Assistentenantworten belegt werden konnte, oder es gab für eine andere Aktion unerlaubt eine URL. Der tatsächliche von Qwen gelieferte Wert wurde nicht gespeichert, daher ist die konkrete Variante nicht gesichert.
- Fehlerbehandlung in `src/worker/chat_task_classifier.py` geändert: Die valide Aktion/Titel/Begründung bleiben erhalten, auch wenn nur die URL unzulässig ist. Die URL wird `None`, also **nicht** als Vorschlag angezeigt oder überwacht. Für `WAIT_GITHUB_ACTIONS` ergänzt der Klassifikator eine Diagnose in der Begründung: `GitHub-Run-URL vom Modell nicht belegt; Vorschlag verworfen.` Kein Fallback auf geratenen GitHub-Link und keine Netzabfrage. Das gilt auch, wenn das Modell ohne vorhandene URL eine erfindet.
- Testfälle in `tests/test_ollama_github_run_selection.py` decken Halluzination, reine Benutzerlinks, nicht-WAIT-Aktionen und fehlende Kandidaten ab; Klassifikation soll `DONE` erreichen ohne eine ungültige URL freizugeben.
- Für den Live-Test denselben Chat nach Branch-Update mit `Letzte Antwort jetzt analysieren` erneut klassifizieren. In der Chat-Diagnose steht zusätzlich die Zahl der tatsächlich erkannten Run-Links. **Null Links** bedeutet, dass noch keine belegbare URL aus Assistentennachrichten vorhanden ist. Freigabe bleibt bis zu gültiger Zuordnung gesperrt.
