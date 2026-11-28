# GUI 3.1: Lesbarkeit und echte geschlossene Detailbereiche (29.11.2026)

**Branch:** `feature/gui-readability-polish-20261129`
**Basis:** `feature/chat-message-actions-gui-20261129`

## Live-Befund
Im Windows-Screenshot der dreispaltigen GUI sind Chat → Nachricht → Analyse endlich nachvollziehbar. Die konkrete Kritik: rechte Spalte bleibt textlastig, interne `DONE`-Codes in der Nachrichtenliste, Ergebnis `SUCCESS` nicht auffällig genug, die als eingeklappt gedachten Abschnitte „Technische Diagnose“ und „GitHub-Runs manuell verwalten“ stehen trotz unchecked-Zustand samt ganzen Textbereichen offen, und eine alte Fehlermeldung (`github_run_link_required`) bleibt sichtbar. **Keine neue Architektur oder Navigation**.

## Anpassungen
- **Bestehende drei Spalten beibehalten.** Nachrichten heißen je nach tatsächlich gespeichertem Status z. B. `Nicht analysiert`, `Analyse läuft`, `Keine Folgeaktion`, `Eingabe erforderlich`, `GitHub: Freigabe erforderlich`, `GitHub: erfolgreich/fehlgeschlagen`. Letzteres nur auf Basis einer explizit freigegebenen Überwachung mit gespeichertem echten GitHub-Status, nicht bloß `Ollama DONE`.
- Rechts die **Begründung des Modells ohne technische Statuswiederholung** anzeigen; Modellherkunft steht separat und unaufdringlich. Vollständige Task-ID und rohe Klassifikation stehen weiterhin nur unter `Technische Diagnose`.
- Das Hauptstatusfeld bekommt einen zurückhaltenden grünen bzw. roten Rahmen nur bei tatsächlich bestätigtem GitHub-Ergebnis.
- Qt-Spezifikum: `QGroupBox.setCheckable(True)` + `setChecked(False)` deaktiviert Kinder, blendet sie aber **nicht** aus. Statt verzweigten `findChildren`-Hacks gibt es nun je einen `QWidget`-Container `technical_content` und `github_content`, dessen `setVisible` an `QGroupBox.toggled` hängt. Beide Container sind beim Start tatsächlich `hide()`, inklusive ihrer Unterelemente. Entsprechend weniger Platzverbrauch rechts.
- Die manuelle Run-Überwachung ist weiterhin vorhanden; URL-Feld wird erst nach Eingabe aktiv. Leere Eingabe kann keine neue Fehlermeldung erzeugen. Alte Fehlermeldung verschwindet bei neuer URL-Eingabe und Chatwechsel. Echte Fehler werden weiterhin angezeigt, wenn eine konkrete ungültige URL eingegeben wird.
- Regressionen `tests/test_message_presentation.py` (Modellzustand vs GitHub-Fakten) und `tests/test_chat_gui_startup.py` (echter PySide6-Fensterstart, Panel tatsächlich unsichtbar und wieder sichtbar, Zustandsanzeige, klare Fehlermeldungen, URL-Eingabe). Workflow-Tests unter Linux und Windows.

## Windows-Test
Vorherige GUI schließen und im Projektverzeichnis:
```powershell
git fetch origin
git switch feature/gui-readability-polish-20261129
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```
Der Fenstertitel muss `Chat → Nachrichten → Aktionen 3.1` anzeigen. Der Benutzer sollte im selben zuvor gezeigten Chat die Nachricht mit GitHub-Ergebnis auswählen und die deutlich verständlicheren Statuslabels sehen. Beide Zusatzbereiche müssen eingeklappt starten und auf Klick öffnen.

## Bewusst nicht geändert
Keine geänderten Berechtigungen, keine automatische ChatGPT-Rückmeldung, kein SSH, keine Ollama-Promptänderungen, keine Datenbankmigration und kein Merge auf `main`. Live-Windows-Abnahme mit echten Nutzerdaten bleibt offen, auch bei grüner CI.
