# Chat → Nachrichten → Analyse / Aktionen (29.11.2026)

Branch: `feature/chat-message-actions-gui-20261129`
Basis: `feature/task-provenance-flow-20261128`

## Ausgangspunkt und Ziel
Der Benutzer wünscht nicht noch mehr Status-Abschnitte, sondern **drei klar verbundene, gleichzeitig sichtbare Spalten**:

1. **Chat:** Alle aktiven, im Browser ausdrücklich zur Synchronisation freigegebenen Chats.
2. **Nachrichten:** Gesamtübersicht sämtlicher synchronisierter Chat-Nachrichten (Benutzer UND ChatGPT), jede einzeln auswählbar; Text der ausgewählten Nachricht unmittelbar darunter.
3. **Mögliche Aktionen / Analyseergebnis:** Nur zur ausgewählten Nachricht gehörende Ollama-Entscheidung, Begründung, GitHub-Run-Freigabe und Ergebnis. Historische Nachrichten werden nie stillschweigend mit der neuesten Entscheidung vermischt.

## Implementierung
- `src/worker/chat_sync_gui.py`: Qt-Dreispaltenlayout `CHATS → NACHRICHTEN → ANALYSE & AKTIONEN`, sichtbarer Versionshinweis **3.0** und Titel `Chat → Nachrichten → Aktionen 3.0`.
- Alle synchronisierten Nachrichten werden einzeln mit fortlaufender Nummer, Rolle, Vorschautext und tatsächlichem Analysestatus aufgelistet. Keine automatische Extraktion nur der letzten Assistentenantwort. Benutzer- und unvollständige Nachrichten bleiben sichtbar und unterscheidbar.
- Beim Anklicken einer Nachricht werden **nur ihr Originaltext und die zu exakt dieser Nachricht und diesem Chat gehörende Task-ID** angezeigt. Die Task-ID wird aus `conversation_id`, `message_id` und `sha256` bestimmt, nicht per bloßer Antwortposition oder bloßem Ollama-Titel.
- Der Worker klassifiziert weiterhin automatisch neue abgeschlossene Assistentenantworten. **Manuelle Analyse nur für die letzte abgeschlossene Antwort** (bestehende `ChatTaskEngine.enqueue(manual=True)`-Semantik), explizit bei der Nachricht selbst.
- Bereits klassifizierte historische Nachrichten können ausgewählt und überprüft werden. Eine alte ChatGPT-Antwort darf nicht plötzlich einen neuen GitHub-Run freigeben; die Freigabe ist weiterhin auf die unveränderte letzte Assistentenantwort beschränkt.
- Ein GitHub-Link, eine notwendige Freigabe und echte Monitorresultate erscheinen nur, wenn sie zur ausgewählten Task-ID gehören; separate freiwillige manuelle GitHub-Verwaltung bleibt einklappbar.
- Die Auswahlnachricht bleibt beim 1,5-s-Refresh erhalten, sofern `(message_id,sha256)` unverändert ist. Ein Chatwechsel öffnet standardmäßig die letzte Nachricht des neuen Chats. Der volle Text wird nur für die ausgewählte Nachricht als `QTextEdit` geladen, nicht für den gesamten Chat.
- Keine neue Persistenz, keine Änderung am Browser-Plugin, keine automatische ChatGPT-Rückmeldung, kein SSH, keine GitHub-API-Freigabe ohne Benutzerklick.

## Regressionen
- `tests/test_chat_gui_startup.py`: echter Qt-Offscreen-Start mit vier Nachrichten und zwei gespeicherten Task-Entscheidungen. Prüft Rollen, Task-Zuordnung zur letzten Nachricht, Auswahl einer Benutzernachricht ohne Task-Leak, Anzeige einer historischen Klassifikation, Sperre historischer GitHub-Freigaben, Erhalt der Auswahl beim Refresh, erneute Auswahl der neuesten Nachricht samt Button.
- GitHub Actions auf `ubuntu-latest` und `windows-latest` plus Python- und Brave-JavaScript-Tests.

## Windows-Abnahme
Vorherige Worker-GUI schließen, dann im Repo:
```powershell
git fetch origin
git switch feature/chat-message-actions-gui-20261129
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```
Sichtbares Kontrollmerkmal: **Version 3.0 / CHATS → NACHRICHTEN → ANALYSE & AKTIONEN**. Verschiedene Nachrichten anklicken; rechts müssen jeweils die passenden Daten erscheinen oder ausdrücklich `Noch keine Analyse`.

## Grenzen
- Ältere, **noch nie analysierte** Nachrichten werden nur angezeigt, nicht eigenmächtig rückwirkend an Ollama geschickt. Eine spätere explizite Einzelanalyse wäre ein separates Feature mit zusätzlichem Task-Persistenzdesign.
- GitHub-Überwachung bestehender Freigaben bleibt funktionsfähig, erscheint für einen Chat aber nur in der jeweiligen Nachrichtenanalyse oder in der optionalen manuellen Monitorliste. Benutzer muss weiterhin separat freigeben.
- Keine Live-Windows-Abnahme mit der echten Nutzerdatenbank und dem tatsächlichen Browser, bis der Benutzer die GUI startet.
- Keine Änderungen an `main`.
