# Active Chat GUI: Phase 1 (2026-11-28)

## Ziel und Abgrenzung
- Nur explizit aktivierte **offene** ChatGPT-Tabs in Brave/Chrome synchronisieren.
- Browser-Erweiterung liest sichtbare User- und Assistant-Turns mit Codeblöcken und liefert sie an eine lokale Python-Anwendung.
- PySide6-Desktop-GUI zeigt parallele Chats und den übertragenen Nachrichtentext.
- **Kein Ollama, keine SSH-Ausführung, kein Auto-Send, keine GitHub-Aktionen** in Phase 1.
- Isoliert von Legacy-Bridge (`extension/`) und deren Port 8765. Neuer Port: 8766.

## Implementiert
- `extension-active/`: neue MV3-Erweiterung, Popup statt Sidepanel; Token-Eingabe und Aktivierung des aktuell geöffneten Chat-Tabs.
- Aktivierung in `chrome.storage.session`: Bindung an **Tab-ID und Chat-Konversations-ID**. Browser-Neustart soll nicht automatisch aktivieren.
- Content-Script gibt kontinuierliche Snapshots aller aktuell im DOM sichtbaren Messages aus. Regelmäßiger Abgleich auch ohne DOM-Events.
- Weitergabe nur wenn Tab aktiviert und Konversation identisch. Tab-Schließung und Navigation entfernen die Aktivierung. Bei Transferproblemen wird ein Folgesnapshot erneut versucht.
- `src/worker/chat_sync.py`: FastAPI über Loopback, token- und Origin-Prüfung, SQLite-Snapshot-Store, begrenzte Nachrichtenzahl und Textgrößen.
- `src/worker/chat_sync_gui.py`: PySide6-GUI, zeigt Nachrichten je Chat, 1,5-s Aktualisierung, Kopierbutton für zufällig erzeugtes Session-Token.
- Neue `gui`-Extra-Abhängigkeit in `pyproject.toml`, Python-API-Regressionstests.
- Store speichert Texte lokal **im Klartext** in SQLite, keine Übertragung an externe Dienste; dies ist für spätere Ollama-Analyse vorgesehen und muss vor produktivem Einsatz datenschutzseitig geprüft werden.

## Installation und Live-Test unter Windows
Im Repository:

```powershell
git fetch origin
git switch feature/active-chat-gui-20261128
git pull --ff-only
py -m pip install -e ".[gui,test]"
py -m worker.chat_sync_gui --extension-id laogocebnhllcalglgakemfeadmheppo
```

1. Brave: `brave://extensions` → Entwicklermodus → **Entpackte Erweiterung laden** → Ordner `extension-active`. Bestehende alte Bridge besser deaktivieren, aber nicht löschen (sie läuft unabhängig).
2. **Wichtig:** Die neue Erweiterung erhält eine **eigene Erweiterungs-ID**. Wird sie aus einem anderen Ordner geladen, ist die ID nicht zwingend identisch mit der bisherigen. Tatsächliche ID von `brave://extensions` verwenden und die GUI mit **dieser** ID starten.
3. In der GUI auf **Bridge-Token kopieren** klicken, in das Popup der neuen Erweiterung eintragen → **Speichern**.
4. In einem geöffneten ChatGPT-Chat im Popup **Aktivieren**. Erst dann werden dessen sichtbare Nachrichten an die GUI übertragen.
5. Mehrere ChatGPT-Tabs getrennt aktivieren. Die GUI zeigt die Nachrichtentexte je Tab und aktualisiert sich laufend.
6. Deaktivieren oder Tab schließen stoppt die Synchronisierung. Bei ausbleibenden Snapshots zeigt die GUI den Tab nach 90 s als nicht erreichbar. Der MV3-Service-Worker fragt parallel alle aktivierten Tabs alle 30 s explizit ab, damit Hintergrund-Tabs nicht allein von gedrosselten Content-Script-Timern abhängen.
7. Alte Bridge auf 8765 ist für diese Phase nicht erforderlich. Keine SSH-Freigaben und keine Ollama-Konfiguration.

Abnahme: Nur aktivierte Tabs erscheinen, User- und Assistant-Nachrichten stimmen inklusive Codeblöcken; parallele Tabs bleiben getrennt; Tab-Wechsel, Reload und Schließen stoppen bzw. aktualisieren die Überwachung. Browser-Live-Nachweis ausstehend.

## Grenzen und offene Punkte
- Nur **im DOM vorhandene** Nachrichten werden erfasst. ChatGPT kann lange Unterhaltungen virtualisieren. Das ist keine Zusage über vollständige historische Chats, auch wenn viele alte Turns sichtbar sind.
- Das Feld `complete` ist in Phase 1 lediglich ein UI-Indikator aus Stop-Button und zwei stabilen Abtastungen, **keine Autorisierung für Aktionen**. Ein stärkerer Abschlussnachweis wird vor dem LLM-Task-Trigger nötig.
- Bei UI-Änderungen von ChatGPT sind DOM-Selektoren erneut zu testen.
- Die GUI markiert Tabs nach 90 s ohne Snapshot als offline. Nach 240 s ohne Lebenszeichen werden deren gespeicherte Nachrichten beim nächsten GUI-Abgleich automatisch gelöscht.
- Die aktuelle GUI ist ein Fenster mit lokalem API-Thread, noch kein separat betriebener Tray-Dienst.
- Bei GUI-Neustart wird ein neues zufälliges Token generiert. Im Browser-Popup erneut speichern.
- Benutzer-Aktionen und Rückmeldungen in ChatGPT bewusst noch nicht implementiert.

## Prüfungen
- GitHub Actions Workflow `tests.yml` für neuen Branch erweitert.
- `py -m pytest -q tests/test_chat_sync.py`
- `py -m pytest -q`
- `node --test tests/*.cjs`
- Live-Abnahme Windows/Brave/PySide6 ausstehend.

## Nächster Schritt
Realen Browser- und GUI-Abgleich durchführen, DOM-Lücken und Snapshot-Grenzen prüfen, dann LLM-Modul auf Chat-Snapshots ansetzen und taskbasierte Benachrichtigungen bauen. SSH bleibt separat.

## Live-Befund und Fehlerkorrektur: Chat-Tab im Popup fehlt (2026-11-28)

- Benutzer sieht funktionsfähiges Erweiterungspopup, aber `Kein geöffneter ChatGPT-Chat in diesem Tab` und `Worker nicht erreichbar / Token fehlt`.
- Identifizierte Schwachstelle: `chrome.tabs.query({active:true,currentWindow:true})` erfasst nur einen aktiven Tab und scheitert, wenn der ChatGPT-Tab in einem anderen Fenster liegt. Das Popup listet jetzt sämtliche geöffneten ChatGPT-Konversationen aus allen normalen Browserfenstern und verlangt eine explizite Auswahl der Chat-/Tab-ID vor Aktivierung. Navigation / Schließen / ID-Konflikt deaktivieren die Überwachung weiterhin.
- Identifizierter zweiter Mangel: API hatte einen Origin-Check, aber keine CORS-Preflight-Unterstützung für den `Authorization`-Header der Erweiterung. Neue streng begrenzte CORS-Middleware erlaubt nur `chrome-extension://<konfigurierte-ID>` und `GET,POST,DELETE`; andere Origins werden abgewiesen.
- Popup unterscheidet jetzt `Token fehlt`, `401 Token ungültig`, `403 Extension-ID stimmt nicht` und `Worker nicht erreichbar`.
- Nach `git pull --ff-only` reicht Erweiterung unter `brave://extensions` neu laden; bei neuer Erweiterungs-ID muss die PySide6-Anwendung mit genau dieser ID gestartet sein. Den Token aus der GUI im neuen Popup eingeben und ChatGPT-Tab aus Dropdown auswählen.
- Python-Regression: OPTIONS/CORS-Preflight von Extension-Origin (inkl. Negativfall); JavaScript-Regression: Mehrfenster-Tabs, explizite Tab-ID-Bindung, Ablehnung ungültiger Ziele, untrusted sender. **Echter Windows-Brave-Retest ausstehend**.

## Live-Befund: Token angenommen, aber Worker meldet HTTP 403 (2026-11-28)
- Nach Auswahl eines Chat-Tabs bleibt `Aktivieren` gesperrt. Benutzer bestätigt, dass die konfigurierte Erweiterungs-ID korrekt ist. Popup ordnete bisher **jeden** HTTP-403-Fehler pauschal einer falschen Erweiterungs-ID zu; das war diagnostisch unzulässig.
- Ursache im API-Vertrag: `require_browser_origin` verwarf auch Requests **ohne** Origin-Header, selbst bei korrekt authentifiziertem Bearer. Privilegierte Browser-Extension-Fetches sind nicht verpflichtet, den Header mitzusenden. Ausdrücklich mitgesendete fremde Origins bleiben nach Korrektur 403, die CORS-Allowlist bleibt unverändert; fehlender Origin verlangt weiterhin das starke Token. Requests mit falschem/fehlendem Token bleiben 401.
- Authentifizierter Health-Check liefert `extension_id`; die Erweiterung prüft explizit `chrome.runtime.id` gegen diesen Wert. Das Popup unterscheidet künftig exakt `worker_http_403` (Origin nicht akzeptiert) und `worker_extension_id_mismatch` (authentifizierte GUI-Konfiguration tatsächlich abweichend) und zeigt seine tatsächliche Extension-ID an.
- Tests: API mit fehlendem Origin und gültigem/ungültigem Token, ausdrücklich fremder Origin, Health-ID; MV3-Background mit abweichender Health-ID. **Echter Brave-/Windows-Test nach Neustart der PySide6-GUI bleibt offen**. Bei weiterhin 403: tatsächlichen GUI-ID-Eintrag und Popup-ID vergleichen und prüfen, ob auf Port 8766 ein alter GUI-Prozess läuft. Keine Tokens in Chat oder Logs kopieren.

## Live-Abnahme: Chatüberwachung aktiviert, GUI bleibt leer (2026-11-28)
- Benutzer bestätigt erfolgreiche Aktivierung. PySide6-Fenster auf `127.0.0.1:8766` zeigt jedoch keine Chats; damit ist die Übertragung eines Snapshots **nicht** bestätigt.
- Im bisherigen `reconcileTab()` wurden fehlender Content-Script-Empfänger und HTTP-Transferfehler still geschluckt. `ACTIVE_TOGGLE` antwortete `active:true`, bevor irgendein Snapshot anerkannt wurde. Kein Beleg für einen Fehler des SQLite-Stores aus dem Screenshot allein.
- Korrektur: Synchronisationsstatus je Tab (`synced`, `no_snapshot`, `content_script_not_loaded`, `conversation_mismatch`, `transfer_error`) mit Zeitstempel, Fehlerkennung und Nachrichtenzahl im Erweiterungs-Worker. Popup zeigt Status, Anzahl bestätigter Nachrichten und bietet `Jetzt synchronisieren` an. Beim Aktivieren wird erster Snapshot nun abgewartet und dessen Status angezeigt.
- Bei einem bereits geöffneten ChatGPT-Tab ohne Content-Script: Gezieltes `chrome.scripting.executeScript` mit `extractor.js` und `bridge.js` und genau ein erneuter Snapshot-Versuch. Nur nach expliziter Aktivierung des konkreten Tab-/Konversationspaares; kein globales Einspeisen in fremde Tabs.
- Regressionstests für erfolgreichen Snapshot, fehlenden Empfänger, Bootstrap, unberechtigten Tab-Sync und parallele Aktivierung. Benutzer muss Branch aktualisieren und Erweiterung unter `brave://extensions` neu laden. Bei fehlerhaftem Transport die angezeigte **Sync-Statuszeile** statt nur einen Screenshot der leeren GUI übermitteln.
- Weiterhin keine LLM-Inferenz, SSH-Ausführung oder automatische Chat-Nachricht.
