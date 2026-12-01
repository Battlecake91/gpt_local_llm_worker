# Architecture v0.1

## Agreed decisions
1. Brave and Python worker run on the same computer.
2. Approval applies to a complete immutable SSH command batch.
3. After an approved SSH batch, return its result to ChatGPT automatically.
4. Observe only newly completed assistant responses.
5. SSH proposals use explicit JSON envelopes; no free-text extraction initially.
6. SSH targets must be preconfigured in an allowlist.
7. Status and approvals live in a Brave side panel.

## Components
- MV3 content script: tracks ChatGPT Stop button lifecycle (running -> absent), waits for DOM stabilization, extracts the final assistant message, attaches conversation identity and a stable deduplication fingerprint. A stopped generation is not automatically a successful completion; distinguish manual cancellation and unexpected DOM states where possible.
- MV3 background/service worker: authenticated localhost communication, delivery retry and tab routing. No SSH credentials in browser.
- Side panel: pending batch review with full host, user, cwd, command text and risk summary; explicit approve/reject; status and audit history.
- FastAPI backend on loopback: schema validation, message queue, Ollama adapter, persistence and state machine.
- Ollama: text classification and status JSON only. Model configurable, benchmark qwen3:4b against alternatives on actual messages. Never authorizes actions.
- SSH executor: executes only approved immutable batches on allowlisted targets, with host-key pinning and bounded output. Command-level failures stop the batch by default.
- Return channel: result is associated with the original tab/conversation; send automatically only after an actual user-approved batch, with bounded output and explicit success/failure labels.

## State machine
CAPTURED -> ANALYZING -> CLASSIFIED
For explicit command proposal: PROPOSED -> AWAITING_APPROVAL -> APPROVED -> RUNNING -> SUCCEEDED|FAILED|UNKNOWN
Rejection: AWAITING_APPROVAL -> REJECTED
After execution: RESULT_PENDING -> RESULT_SENT|RESULT_SEND_FAILED

Persist transitions before side effects. On restart, RUNNING becomes UNKNOWN until reconciled, never blindly retried. Approval is bound to a hash of the canonical batch. A changed batch requires new approval. Queue deduplicates captured messages and result submissions.

## Constraints
A browser UI is not a stable API. Selectors and completion heuristics must be covered by DOM fixtures and tested against UI changes. Auto-send is disabled for unapproved, inferred, or merely classified content. Never allow automatic model-to-model command execution.

## Implementation sequence
1. JSON schemas, fixtures, state machine, SQLite tests.
2. Extension observation and side panel with mocked backend.
3. Ollama adapter and reproducible model benchmark.
4. SSH mock executor and approval gates.
5. End-to-end integration, explicit opt-in live testing.


## Implemented bridge slice (feature/brave-chat-bridge)
`extension/bridge-core.js` implements IDLE / GENERATING / FINALIZING / COMPLETED / CANCELLED / ERROR and waits 650 ms after the Stop button disappears. The content script observes DOM changes, extracts rendered multiline text, and establishes a baseline so pre-existing messages are not imported. The background service worker queues captures, authenticates on loopback and routes outbound staging to the originating tab and chat. The side panel currently shows connection, generation state, last capture, transfer, outbound status, queue and errors; full approval controls belong to a later worker integration.

`mock/backend.py` is an in-memory fixture only, not the future durable SQLite service. Browser-side `SUBMIT_CLICKED` is distinct from server-confirmed delivery. See [bridge contract](bridge-protocol.md). A real Brave smoke test remains mandatory.

## Security foundation implemented after Brave bridge (2026-11-14)

- `worker/ssh_protocol.py`: parses the **existing** `kind:"ssh_batch"` JSON schema from [protocol](protocol.md), without command inference, shell interpretation or network access. Operator-configured host aliases only. SHA-256 approval digest covers target, working directory, all ordered command IDs/text/timeouts and description.
- `worker/approval_state.py`: independent SQLite proposal/approval ledger; origin tab and conversation immutable. Only a separate, authenticated operator UI may call its `approve()` method. The method is not itself an authentication boundary. `APPROVED → RUNNING` is one-time and persisted; restart reconciliation maps `RUNNING → UNKNOWN`.
- `extension/background.js`: before an auto-send attempt, an authenticated one-use claim must match immutable job ID, human-approval ID, host ID, complete command digest, browser-computed result digest, outbound ID and origin. Invalid bindings become terminal local blocked receipts. Existing STAGE_ONLY operation is unchanged.
- `mock/backend.py`: still an in-memory loopback fixture, but requires claim bindings and locks one-time claim consumption. It cannot create genuine human approval through public endpoints.
- The actual SSH executor, credentials/host-key configuration, operator approval UI, production FastAPI/SQLite integration, output redaction and real auto-send test are **not yet implemented**. Do not conflate successful contract tests with authorization to execute commands.

### Isolierter UI-Freigabeschritt

Das Brave-Seitenpanel besitzt jetzt eine ausdrücklich als Mock bezeichnete SSH-Review-Ansicht. `GET /api/bridge/v1/ssh/proposals` zeigt offene, validierte Vorschläge einschließlich unveränderlichem Digest und vollständig geordnetem Block. `approve/reject` wird nur nach einer separaten Benutzeraktion in der vertrauenswürdigen Extension-Seite weitergeleitet; die Mock-API fordert Bearer-Token und prüft Ursprung und Digest erneut. Ohne konfigurierte `BRIDGE_ALLOWED_HOSTS` und `BRIDGE_APPROVAL_DB` ist diese Review-Funktion inaktiv. Ein bestätigter Vorschlag aktiviert weder Executor noch Auto-Send.

### Offline SSH fixture executor (2026-11-15)

`worker/mock_executor.py` konsumiert `ApprovalStore`-Datensätze nur im Status `APPROVED` mit passender Approval-ID, Hostkonfiguration und frisch nachberechnetem Batch-Digest. Eine Fixture-Map liefert vorgegebene stdout/stderr/Exitcodes/Timeoutflags; der Executor führt die gespeicherten Befehle **niemals** aus. Vor der simulierten Bearbeitung persistiert er `RUNNING`, und schreibt anschließend terminalen Batchstatus sowie begrenzte Resultate atomar nach SQLite. Der optionale explizite Aufruf `worker.mock_cli`/ `windows-brave-simulate.ps1` kann einen bereits im Panel bestätigten Mock-Auftrag genau einmal simulieren. Kein API-Endpoint startet die Simulation automatisch, und kein Browser-Auto-Send ist angeschlossen.

### Read-only mock result observation

The isolated mock backend now exposes authenticated `GET /api/bridge/v1/ssh/mock-results`. It lists a bounded window of completed SQLite fixture results joined to their original host, tab and conversation. The MV3 background permits `LIST_MOCK_RESULTS` only from its exact trusted `panel.html` origin. The side panel renders each result inside a collapsed details element using `textContent`. This path cannot claim an SSH job, simulate one again or enqueue ChatGPT outbound text.

### Unwired OpenSSH transport contract

`worker/ssh_transport.py` defines operator-side pinned `SSHHostConfig`, isolated OpenSSH argv/known_hosts construction and a bounded process runner. It is **not imported or used** by `mock/backend.py`, the Chrome extension, the mock executor or any scheduler. Only fake-runner offline tests are permitted at this stage; real host connectivity, trusted operator authorization and durable result routing are separate forthcoming gates. A local `ssh` kill cannot guarantee the remote shell stopped: uncertain executions must remain `UNKNOWN`, not replayed.

### Offline ApprovalStore-to-Transport Contract (2026-11-15)
`worker/execution_coordinator.py` bridges a previously approved SQLite batch to an injected **fixture-only** transport for test coverage of ordered command execution, immutable digest validation, single-use `APPROVED → RUNNING`, terminal result persistence, fail-stop, and crash recovery to `UNKNOWN`. It deliberately rejects ordinary transport objects and has no endpoint, CLI, or scheduled entry point. An additional `FixtureOnlyPermit` object must be supplied by test code. This marker is not a production authentication mechanism; do not connect it to HTTP, UI or real SSH. A distinct, authenticated real execution authorization and durable audit trail are required for any future live integration.

### Provenienz von Freigaben
SQLite-`ssh_batches.approval_scope` trennt `MOCK` von einer künftig separaten `LIVE`-Freigabedomäne. Migration älterer Datenbanken markiert jeden Altauftrag als `MOCK`, ein Trigger macht den Scope unveränderlich. Alle vorhandenen Browser-/Simulator-/Offline-Koordinator-Schnittstellen bleiben Mock-exklusiv. Ein produktiver Live-Executor darf nur einen noch zu definierenden, eigenständig authentifizierten Live-Approval-Vertrag und eine gesonderte atomare Claim-/Audit-Kette akzeptieren.

### Nicht verdrahtetes LIVE-Journal
`worker/live_approval.py` definiert `LiveApprovalLedger` in eigener SQLite-Tabelle `live_proposals`, getrennt vom historischen `ssh_batches`-Mock-Katalog. Bereits beim Vorschlag werden exakte Befehlsdaten, Herkunft und eine vollständige Zielidentitäts-Bindung festgeschrieben. `approve()` und `claim_execution()` werfen absichtlich Fehler, kein produktiver SSH-Aufruf kann entstehen. Dies ist lediglich Datenmodell und offline testbarer Sperrvertrag, noch kein Benutzer-Authentifizierungsverfahren oder Hostkey-Nachweis.

### Noch nicht angeschlossene Operator-Verifikation
`worker/operator_auth.py` implementiert separat scrypt-basierte Passwortverifikation sowie kurzlebige One-Shot-Tickets, strikt an Host-/Command-Digests und Ursprung gebunden. Es wird nicht von `LiveApprovalLedger`, FastAPI, Brave, CLI oder dem SSH-Executor importiert. Die vorhandene `approve()`-Sperre bleibt bestehen. Tests nutzen nur synthetische Passwörter und lokale Funktionsaufrufe.

### Isolierter LIVE-Freigabe-Gate
`OfflineLiveApprovalGate` in `worker/offline_live_gate.py` bindet einen zuvor extern erzeugten LIVE-Vorschlag an ein im lokalen Operator-Authentifikator einmalig erzeugtes Ticket. In einer SQLite-Schreibtransaktion validiert er Payload und Digest, verbraucht das Ticket, aktualisiert den Zustand und schreibt die unabhängige Audit-Zeile. Alle HTTP-/Browser-/SSH-Einstiegspunkte bleiben davon unberührt; `claim_execution` im LIVE-Journal bleibt absichtlich deaktiviert. Audit-/Authentifizierungstests sind reine Python-Fixtures.

### Persistenz des Betreiber-Credential-Records
`worker/operator_credentials.py` ist ein isolierter Dateispeicher für den gesalzenen scrypt-Verifikator. Windows nutzt DPAPI (Current User); POSIX erfordert `0600`/eigenen Dateibesitzer sowie ein nicht durch Dritte beschreibbares Verzeichnis. Die Datei wird exklusiv erstellt und niemals überschrieben. Das Modul wird weder von `mock/backend.py` noch der Erweiterung, SSH-Ausführung oder einer aktivierten LIVE-API verwendet. Ein wirkliches Betreiber-Enrollment und die dauerhafte Fehlversuchssperre sind separate Arbeitsblöcke.

### Persistente Authentifizierungsdrossel (unverdrahtet)
`PersistentOperatorVerifier` serialisiert Passwortprüfungen verschiedener Instanzen über SQLite `BEGIN IMMEDIATE`. Die begrenzten Fehlversuche, Sperrfrist und zuletzt gesehene Uhrzeit sind pro Betreiber gespeichert; ein Neustart setzt die Sperre nicht zurück. Das ist ein reiner Offline-Vertrag und keine Browser-/HTTP-Freigabe. Der künftige Authentifizierungs-Einstieg darf den darunterliegenden `OperatorAuthenticator` nicht direkt als Umgehung aufrufen.

### Offline Operator Login → LIVE Approval
`TrustedOfflineOperatorFlow` in `worker/trusted_operator_flow.py` verknüpft die bereits gespeicherte Betreiberidentität mit der neustartfesten Fehlversuchssperre und dem atomaren LIVE-Audit-Gate. Die öffentliche Methode `approve(request_id, password)` akzeptiert keine Ziel-/Digest-Overrides und benutzt ausschließlich die Bindungswerte des bestehenden `live_proposals`-Datensatzes. Kein CLI-/HTTP-/Brave-Import, kein SSH-Aufruf. Ein künftiges vertrauenswürdiges Benutzerinterface muss diesen Weg nutzen, niemals einen direkten `OperatorAuthenticator.verify_for_proposal`-Aufruf.

### Lokaler Betreiber-Review, ausdrücklich ohne SSH-Ausführung
`OperatorReviewController` (`worker/operator_review.py`) validiert Zielhost und vollständigen Command-Digest, bereitet das vollständige Anzeigeobjekt auf und verlangt vor `TrustedOfflineOperatorFlow.approve` eine explizite Full-Batch-Bestätigung. `worker/operator_review_gui.py` stellt diese Freigabe in einer ausschließlich manuell geöffneten Tkinter-Oberfläche dar. Benutzerpasswörter werden nicht in CLI-Argumente gegeben. Weder der Mock-Bridge-Server noch die Brave-Erweiterung sind beteiligt. Das Vorhandensein einer LIVE-Freigabe startet keinerlei SSH-Kommando.

### Lokales Operator-Setup ohne Ausführung
`worker/operator_setup.py` ist ein ausschließlich manuell aufrufbares Terminal-Enrollment. Es erzeugt in einem angegebenen lokalen absoluten Verzeichnis eine nicht überschreibbare gesalzene Betreiber-Credential und die dauerhafte Rate-Limit-Datenbank. Die GUI nutzt die bereits existierenden Dateien, aber das Setup legt weder Host-Allowlist noch LIVE-Auftrag an. Keine Auto-Integration mit Brave, kein SSH-Start.

### Betreiberkontrollierte SSH-Host-Allowlist
`worker/operator_hosts.py` erstellt offline den ersten Host-Allowlist-Datensatz im bestehenden Format von `worker/operator_review_gui.load_local_targets`. Das Ziel wird beim Review durch den Target-Digest gebunden; der Parser verlangt den vollständig übereinstimmenden öffentlichen Hostkey und den aus einer unabhängigen Quelle bestätigten SHA-256-Fingerprint. Die Verwaltung ist vom separaten, weiterhin unverdrahteten `worker/ssh_transport.py` entkoppelt und kann keine SSH-Verbindung aufbauen. Weitere Hosts und Änderungen an bestehenden Einträgen sind noch nicht implementiert.

### LIVE-Bridge-Auftragseingang (opt-in, nur Vorschläge)
`worker/live_capture_api.py` ist ein separater FastAPI-Server, der den vorhandenen MV3-POST-/captures-Transport auf `127.0.0.1` bedient. Er ist über ein eigenes starkes lokales Token und eine einzige ausdrücklich angegebene Extension-Origin geschützt. SQLite speichert Capture-Dedup und validierte unveränderliche LIVE-Proposals in einer Transaktion; für Nicht-SSH-Nachrichten bleibt nur ein Content-Hash. Aufträge werden **nicht** in das Mock-Approval-Journal übertragen. Der bestehende Brave-Mock-Review-Endpunkt und die Outbound-Queue bleiben im LIVE-Service leer; es gibt keine Approve-/Reject-/SSH-/Auto-Send-Route. Der Betreiber sieht offene IDs separat per `worker.live_review_launcher --list` und startet den bekannten Tkinter-Dialog bewusst mit `--request-id`. Dieser prüft den Befehls- und Zieldigest erneut und kann einen SQLite-Audit-Eintrag erstellen, aber keine SSH-Verbindung starten.

## Ollama-Analyse normaler Antworten (Phase 1, 2026-11-23)

Der Opt-in-Analyzer `worker/ollama_analysis.py` nimmt vorhandene vollständige Shell-Fences (auch unbeschriftete) und eindeutig markierte `$ befehl`-Terminalzeilen aus der abgeschlossenen Assistant-Antwort und übergibt die Antwort an ein konfiguriertes Ollama-Profil. Strikte lokale Prüfung erzwingt, dass **jeder** vom Modell genannte Befehl wortgleich einem vollständigen Quellcodeblock entspricht. Die Host-Allowlist kommt ausschließlich aus der lokalen Betreiberkonfiguration. Ohne eindeutigen Host kann kein ausführbarer LIVE-Proposal entstehen. Metadaten (`green/yellow/red`, Grund, Modell, Host) werden separat in `ollama_suggestions` gehalten; bestehende LIVE-Proposals behalten den unveränderlichen Digest. Das ist ein Vorschlagsweg, keine Autorisierung. Die bestehende JSON-Verarbeitung bleibt im nicht aktivierten Legacy-Modus verfügbar.

## Aktive Chats in GUI 3.1

- `extension-active` übermittelt sichtbare Nachrichten aus ausdrücklich aktivierten Tabs. Das Content-Script tastet Stop vor der verzögerten Snapshot-Übertragung ab und wartet nach dem Ende auf eine stabile Textfassung. Nach verpasstem Stop kann es einen frischen Benutzerbeitrag mit dem passenden Assistentenbeitrag verknüpfen. Der Worker bestätigt denselben abgeschlossenen Beitrag dann über zwei übereinstimmende Snapshots. Wechsel der Konversation, Verlauf und beobachteter manueller Abbruch begründen keinen Auftrag.
- `ChatStore` speichert Abschlussmarker in derselben Transaktion wie den Snapshot. `ChatTaskEngine` verwendet Konversation, Nachrichten-ID und Textdigest als Analyseidentität. Er analysiert eine nachweislich erfasste Fassung oder eine manuell ausgewählte abgeschlossene Antwort mit dem Kontext bis zu dieser Nachricht. Neue Task-Zeilen archivieren die genaue Textfassung. Die GUI zeigt die Analyse für genau diese Fassung und merkt sich die Nachrichtenauswahl je Chat.
- Bei aktivem `capture_state` erkennt `ChatStore` auch neue Paare aus dem Verlauf akzeptierter Snapshots desselben Browserdokuments. Ein Startsnapshot dient als Basis. Nur ein neues Nutzer- und Antwortpaar unmittelbar nach dieser unveränderten Basis kann ohne direktes DOM-Signal eingereiht werden.
- `ChatTaskClassifier` verarbeitet das strukturierte Ollama-Ergebnis als Vorschlag. `command_sources` und `match_commands` aus der früheren Ollama-Sicherheitsanalyse prüfen vollständige Originalquellen. Bei ausdrücklich angeforderter, wortgleicher Wiederholung eines erkennbaren Befehls zeigt der Worker diese Quellen auch bei `NO_ACTION` zur Prüfung an. Die ausdrücklich angeforderte Wiederholung einer wortgleichen Erklärung bleibt ohne Folgeaktion. `command_review` ergänzt die Anzeige um Shell-Typ, lokale Risikoregeln und eindeutige, lokal konfigurierte Aliase. Analyse und Ausführung haben getrennte Vertrauensgrenzen.
- Für einen eindeutigen direkten Nutzerauftrag prüft der Worker die neue Antwort auf die kanonische Run-URL, bevor er die Ollama-Warteschlange verwendet. Er speichert Aufgabe, Zuordnung und Aufnahme in die lesende API-Überwachung atomar. Ollama-Vorschläge werden weiterhin manuell freigegeben. Der Monitor hält abgeschlossene Runs an und persistiert Beanspruchungen von Abschluss- und endgültigen Fehlerbenachrichtigungen. Bei Rate Limits berücksichtigt er `Retry-After` und `X-RateLimit-Reset` und pausiert weitere Abfragen. [GitHub REST API Rate Limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
- `ChatOutbox` speichert GUI-Entwürfe, gebunden an Tab, Konversation, Dokumentkennung und Nachrichtenfassung. Die Erweiterung bietet eine eigene Popup-Vorschau. Auf Bestätigung folgt ein atomarer Claim, dann prüft das Content-Script Ursprung und Composer. Ein neuer passender Beitrag dient als positiver Versandbeleg.
- Für feste Kurzantworten speichert die Outbox das Opt-in je Konversation, die Herkunft neu beobachteter Abschlüsse und den einmaligen Versand pro Run oder Fortsetzung. Ein GUI-Klick autorisiert ebenfalls einen sichtbaren Vorschlag. Die Bridge fragt beim Tababgleich versandbereite Kurzantworten ab und verwendet dafür denselben Claim- und Receipt-Pfad mit einer zusätzlichen Prüfung des neuesten abgeschlossenen Assistentenbeitrags.
- Ein ausdrücklich angeforderter Wiederholungsversuch unter derselben Run-ID ersetzt den abgeschlossenen Cache-Status durch eine laufende Abfrage. Die Run-Nummer des Versuchs gehört zur eindeutigen Zustellung eines CI-Ergebnisses.
- Neue Überwachungsaufträge für einen bereits abgeschlossenen Run lösen eine neue Abfrage aus. Ein verkürzter Folgeauftrag muss auf die letzte freigegebene Run-Zuordnung desselben Chats passen.
- Bei einem noch offenen CI-Vorschlag kann die GUI die gespeicherte Browser-Beobachtung nutzen, um den aktuellen Auftrag erneut zu prüfen. Das setzt ein unverändertes Browserdokument und ein Opt-in für Autoantworten voraus.
- Ollama wählt Befehle über nummerierte Kandidaten aus der ausgewählten Antwort. Der Worker prüft Auswahl und Anzahl und verwendet die vollständige lokale Quelle in Nachrichtenreihenfolge. Bei Befehlsprüfung, nötiger Eingabe oder Fortsetzung speichert das Aufgabenregister den Lesestatus getrennt vom Versuch einer Desktop-Meldung. Die GUI kann offene Einträge auch ohne einen aktuell synchronisierten Tab anzeigen.
- Inline-Text und frei stehende Zeilen kommen bei erkennbarer Terminalsyntax als Befehlsquelle infrage. Ein eindeutiger CI-Wartehinweis für einen Pull Request erhält einen PR-Wartezustand, wenn die Antwort keinen ausführbaren Befehl enthält. Die GUI kann die Checks separat von einem belegten einzelnen Workflow-Run anzeigen.
- Das Aufgabenregister behält den Titel seiner Ursprungskonversation nach dem Schließen des Tabs. Die Desktop-Meldung zeigt den Titel, die für die Aktion bestimmte Eingabeart und die konkrete Anforderung aus der Analyse.
- HTTP 404 bei einem Run ohne gesetztes `GITHUB_TOKEN` kann einen zweiten lesenden Abruf über die vorhandene Anmeldung der GitHub-CLI auslösen. Die Prüfung von Run-ID, URL, Status und Ergebnis gilt für beide Antworten. Ein neuer ausdrücklicher Auftrag für denselben Run kann einen früheren Abruffehler erneut prüfen.
- Der GitHub-Monitor prüft bei aktivem Chat-Opt-in aktuelle PR-Farbaufträge im Hintergrund. `github_pull_checks` bewertet die commitgebundene Checkliste. `TaskRunLinks` speichert Einzelchecks und Gesamtergebnis an der genauen Chat-Aufgabe. Die Outbox verwendet PR und Commit für die Einmaligkeit der Farbantwort.

## Lokale Weboberfläche

- `ChatRuntime` erstellt den gemeinsamen Chat-Speicher, die Ollama-Warteschlange und den GitHub-Monitor. Der Standalone-Start taktet den Runtime in der FastAPI-Lebensdauer. In Qt mit `--web` übernimmt der vorhandene Qt-Timer diese Aufgabe. Die Qt-Variante erzeugt weiterhin Windows-Benachrichtigungen.
- Die Oberfläche liest die Aufgabenliste, Runs und den zuletzt synchronisierten Zustand eines ausgewählten Chats. Aktionen für die aktuelle Antwort sind an Tab, Konversation, Nachrichten-ID und SHA-256 gebunden. Die Bestätigung eines CI-Vorschlags verwendet die anhand des Chats belegte Run-URL.
- Die SSH-Vorschau wendet `parse_ssh_request` auf die aktuelle abgeschlossene Assistentenantwort an. Sie verwendet die lokal geladene Host-Zuordnung, berechnet daraus den öffentlichen Fingerprint und verwendet `command_review` für die Gefährdungsbeurteilung. Die Vorschau endet vor dem separaten Offline-Freigabejournal. Die Desktop- und Web-Startpunkte importieren keinen LIVE-Auftrag aus dieser Vorschau.
- Der optionale Workbench-Testmodus verwendet `SSHRehearsal` mit eigenem Mock-Journal und festen Antworten. Er verbindet die Vorschau mit einem einmaligen lokalen Testklick und hält den Testzustand pro Tab, Konversation und Nachrichtenfassung fest.
- Die Ansicht für gewöhnliche ZFS-Lesebefehle nutzt dieselbe lokale Regel wie die Befehlsprüfung. Sie extrahiert den Originaltext aus der synchronisierten Antwort und benötigt dafür kein Ollama-Ergebnis.
- Die feste ZFS-Verbindungsprobe ist ein explizit gestarteter lokaler CLI-Pfad. Er nutzt die Host-Pinning- und OpenSSH-Argumentfunktionen aus dem SSH-Transport. Der interaktive OpenSSH-Prozess hängt direkt am Terminal. Die Chat- und Browser-Pfade können ihn nicht starten.
- Die getrennte Workbench-Diagnose hat einen expliziten Startparameter pro gepinntem Alias. Sie extrahiert Originalbefehle der aktuellen Antwort und lässt ausschließlich eng definierte lesende Formen zur manuellen Bestätigung zu. Der begrenzte Prozessoutput wird als Textvorschlag zurückgegeben. Das Antwortfeld verwendet beim Übergeben die bestehende manuell freizugebende Outbox.

