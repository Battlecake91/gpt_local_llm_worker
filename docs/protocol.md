# Message protocol v1

ChatGPT must provide a fenced JSON object explicitly labeled as a worker request. Only exact schema-compliant requests become proposals. Natural-language commands remain inert.

Example:
```json
{
  "schema_version": 1,
  "kind": "ssh_batch",
  "request_id": "example-001",
  "target": "nas",
  "working_directory": "/tmp",
  "commands": [
    {"id": "check-host", "command": "uname -a", "timeout_seconds": 15}
  ],
  "description": "Read-only host identification"
}
```

The server validates IDs, command lengths, target allowlist, max commands and timeout bounds. It canonicalizes the batch and computes an approval digest. Approval never accepts edited command text. Future prose recognition may suggest a draft proposal, but it cannot bypass explicit schema validation and user approval.

Example execution result:
```json
{
  "schema_version": 1,
  "kind": "ssh_batch_result",
  "request_id": "example-001",
  "status": "succeeded",
  "commands": [
    {"id": "check-host", "exit_code": 0, "stdout": "...", "stderr": ""}
  ]
}
```

Never interpret an assistant's claim of successful execution as an actual execution result. Only executor-generated results may be returned as such.


## Browser transport (separate from SSH batch protocol)
The versioned `/api/bridge/v1` transport carries completed assistant messages and outbound stage/send requests. It does not change the `ssh_batch` schema or authorize SSH commands. See [bridge transport protocol](bridge-protocol.md). The mock backend exposes a one-use claim fixture but does not implement actual human approval. A browser send-click acknowledgement must not be mistaken for ChatGPT server acceptance.

## Implementierter Offline-Validator und Freigabekatalog

Der Parser `worker/ssh_protocol.py` implementiert **exakt das obige `kind:"ssh_batch"`-Schema**. Einmaliger JSON-Fence oder reines JSON; keine Befehlsinterpretation aus gewöhnlichem Text. `target` muss ein vorab konfigurierter Alias sein. `working_directory` muss absolut sein und darf keine `..`-Segmente enthalten. Maximal 32 Befehle; jeder benötigt eindeutige `id`, nichtleeren `command` (bis 8192 Zeichen) und ganzzahligen `timeout_seconds` von 1 bis 300. Mehrdeutige doppelte JSON-Schlüssel und unbekannte Felder sind verboten.

Der `command_sha256` wird gebildet aus kanonischem UTF-8-JSON (mit sortierten Schlüsseln, kompakten Separatoren und `ensure_ascii=False`) über **`schema_version`, `target`, `working_directory`, die vollständig geordnete `commands`-Liste mit IDs/Befehlen/Timeouts und `description`**. `request_id` ist ein eigenständiger persistenter Identitätsschlüssel; Ursprungstab und Chat-ID werden separat mit diesem Schlüssel gespeichert. Jede Änderung an einem dieser Inhaltsfelder erzeugt einen anderen Digest.

`worker/approval_state.py` legt diese Aufträge in SQLite als `PROPOSED` ab, verhindert `request_id`-Kollisionen, erlaubt eine spätere explizite Einmalfreigabe **nur** mit exakt passendem Digest, und hält `RUNNING` über den Transaktionsabschluss vor jedem möglichen Ausführungsstart fest. Nach Neustart kann `RUNNING` zu `UNKNOWN` überführt werden, niemals automatisch erneut zu `RUNNING`.

**Noch nicht implementiert:** authentifizierte operatorseitige Freigabe-UI, produktiver API-Endpunkt, SSH-Executor, Hostkey-Pinning, Ausgabelimits, vollständiger Audit-Log und tatsächliche resultierende Browser-Auto-Send-Integration. Die Klasse `ApprovalStore.approve()` setzt voraus, dass ihr Aufrufer zuvor eine menschliche, authentifizierte Aktion geprüft hat; sie führt diese Prüfung nicht selbst durch.

### SSH-Transportstatus (2026-11-15)

Ein eigenständiger OpenSSH-Adapter erzeugt argv-Aufrufe mit isoliertem Hostkey-Pin, nichtinteraktiver Anmeldung und realer Prozess-Timeout-Grenze. **Er ist nicht mit dem Protokoll-Parser, dem Freigabe-Store oder der Brave-API verbunden.** Ein gültiger `kind:"ssh_batch"`-Auftrag oder eine Mock-Freigabe lösen daher nach wie vor **keine reale SSH-Verbindung** aus.

### Brave-Extraktion und unbeschriftete JSON-Codeblöcke (2026-11-23)
Die Brave-Erweiterung kann einen gerenderten JSON-Codeblock als `\`\`\` ... \`\`\`` ohne Sprachlabel extrahieren. Der Validator akzeptiert deshalb jetzt neben reinem JSON und `\`\`\`json` auch **einen einzigen unbeschrifteten JSON-Fence** innerhalb einer erklärenden Antwort. Das innere JSON muss weiterhin das vollständige `schema_version:1`, `kind:"ssh_batch"`-Schema erfüllen. Bei mehreren unbeschrifteten/JSON-Fences wird die Verarbeitung als mehrdeutig abgelehnt. Gewöhnlicher Fließtext bleibt inert. Die Erkennung schreibt nur einen `PROPOSED`-Vorschlag ins LIVE-Journal; keine SSH-Ausführung oder Browser-Auto-Send-Freigabe wird dadurch möglich. Ein bereits mit `accepted` quittierter Capture wird nicht rückwirkend neu geparst: nach Worker-Neustart muss eine **neue** vollständig abgeschlossene Antwort gesendet werden.

## Normale Antwort statt JSON-Envelope (Ollama Phase 1)

Optionales `--ollama-profiles` aktiviert die Erkennung von `bash`, `sh`, `shell` und `console`-Fences, unbeschrifteten Fences und ausdrücklich mit `$ ` markierten Terminalzeilen in gewöhnlichen Assistant-Antworten. Ollama liefert **intern** `actionable`, `commands`, `host`, `risk`, `reason`. Der Worker akzeptiert nur komplette unveränderte Fences und allowlistete Host-Aliase. Die validierten Befehle werden danach in das **bestehende** `kind:"ssh_batch"`-Schema für ein unveränderliches LIVE-Proposal überführt. Kein JSON ist mehr auf ChatGPT-Seite nötig, wenn dieser Modus aktiviert ist. Legacy-JSON ohne Ollama bleibt für Kompatibilität erhalten. Eine Modellklassifikation ist niemals eine Freigabe. Die erweiterte Erkennung freistehender Shellzeilen und automatische Verarbeitung mehrerer einzelner Befehle je Block sind noch offen.

## Aktive Chat-Bridge und manuelle Entwürfe

Der separate Loopback-Pfad `/v2` authentifiziert jede Anfrage per Bearer-Token. `POST /v2/snapshot` enthält weiterhin Tab, Konversation, Generierungsstatus und geordnete Nachrichten. Die folgenden Angaben zur Herkunft sind optional.

- `document_nonce` bindet einen GUI-Entwurf an das Browserdokument und die Konversation. Sie ändert sich beim Neuladen oder beim Wechsel der Konversation.
- `completed_message_id` bezeichnet genau den letzten abgeschlossenen Assistentenbeitrag des Snapshots. Der Worker hält den Marker bei vorübergehend abweichenden Snapshots bis zu 90 Sekunden zurück. Wiederholungen werden über Konversation, Nachrichten-ID und Digest derselben Fassung dedupliziert.

Fehlt `completed_message_id`, kann `observed_prompt_id` die unmittelbar vorausgehende, aktiv beobachtete Benutzernachricht bezeichnen. Der Worker bestätigt diesen Ersatzweg erst bei zwei übereinstimmenden abgeschlossenen Snapshots mit mindestens zwei Sekunden Abstand. Dokument, Konversation, Benutzernachricht und Antwortfassung müssen identisch sein.

Seit Bridge 0.2.3 kann `capture_state` in einem fertig geladenen, ausdrücklich synchronisierten Dokument `tracking` oder `cancelled` melden. Mit `tracking` kann der Worker einen neuen Nutzer- und Assistentenbeitrag unmittelbar nach dem zuvor beobachteten vollständigen Paar auch ohne die beiden direkten Marker aufnehmen. Er verlangt stabile IDs, identischen bisherigen Text und mindestens zwei Sekunden zwischen den Bestätigungen des neu angehängten Paars. Erstaufnahme, Reload und geändertes bisheriges Paar beginnen eine neue Basis. `cancelled` sperrt die automatische Aufnahme des betroffenen Paars.

Die Ollama-Kategorien sind `NO_ACTION`, `REVIEW_COMMAND`, `WAIT_GITHUB_ACTIONS`, `CONTINUE_REQUIRED`, `USER_INPUT_REQUIRED` und `ERROR`. Der Worker speichert `QUEUED`, `ANALYZING`, `DONE`, `ERROR` und `STALE` separat als Analysezustände. `DONE` bezeichnet eine gespeicherte Analyse. GitHub-Ergebnisse stammen aus der geprüften API-Antwort.

Ein direkt erkannter GitHub-Überwachungsauftrag wird als `WAIT_GITHUB_ACTIONS` mit `run_resolution: "direct_request"` und zugeordnetem Run gespeichert. Die gespeicherte Aufnahme startet den vorhandenen Monitor für genau diesen Run. Der direkte Pfad benötigt einen neuen Abschluss im synchronisierten Chat, einen passenden unmittelbar vorherigen Nutzerbeitrag und eine eindeutige Run-URL aus diesem Beitrags-Paar.

Ollama referenziert Befehlsquellen im strukturierten Ergebnis mit `command_indices`. Die IDs beginnen bei eins und beziehen sich auf die `command_candidates` derselben Anfrage. Der Worker persistiert die validierten Originalbefehle. `notified` erfasst den lokalen Meldungsversuch und `acknowledged` das explizite Markieren als gelesen in der GUI. Das Bridge-Protokoll enthält diese Zustände nicht.

`USER_INPUT_REQUIRED` kann `required_input_kind` mit `FILE_UPLOAD`, `APPROVAL`, `DECISION`, `INFORMATION`, `MANUAL_STEP` oder `OTHER` speichern. Die konkrete Bitte steht weiterhin in `required_input`. Die Desktop-Meldung verwendet eine allgemeine Eingabeart, wenn ein älterer Eintrag diese Klassifikation noch nicht enthält.

Ein in Qt angelegter Entwurf startet in `AWAITING_APPROVAL`. `GET /v2/outbound/{tab_id}/{conversation_id}` liefert die Vorschau. Nach Klick im Erweiterungs-Popup übernimmt `POST /v2/outbound/{job_id}/claim` den im Popup geprüften Text einmalig und persistiert `SENDING`. Der Claim ist an Tab, Konversation und Dokument gebunden und liefert eine Claim-ID sowie die Ursprungsnachricht und ihren Digest. `POST /v2/outbound/{job_id}/receipt` akzeptiert für diese Claim-ID genau einen Abschluss. `SENT` verlangt die ID eines neu sichtbaren passenden Benutzerbeitrags. `FAILED` trägt einen begrenzten Fehlercode. Ausbleibende Receipts enden nach 60 Sekunden mit `delivery_uncertain`. `POST /v2/outbound/{job_id}/cancel` oder die lokale GUI können vor dem Claim `CANCELLED` setzen. Ein Browser-Klick allein gilt nicht als Beleg für die Zustellung.

Bridge 0.2.4 fragt per authentifiziertem `POST /v2/outbound/{tab_id}/{conversation_id}/ready` eine fest vorgegebene Antwort für den aktiv synchronisierten Chat ab. Die Outbox speichert sie als `READY`, wenn der Nutzer den Vorschlag angeklickt oder für einen neu beobachteten Abschluss im Chat Autoantwort aktiviert hat. Der Claim setzt dafür `approved_reply: true`, verlangt den unveränderten Text und liefert `latest_only: true`. Die Erweiterung prüft den neuesten vollständigen Assistentenbeitrag unmittelbar vor dem Klick. Der bestehende Receipt bestätigt auch diese Antworten. Ein verbrauchter Claim wird bei unklarem Versandstatus nicht erneut gesendet.

Bridge 0.2.5 berücksichtigt auch lokalisierte Composer-Sendeknöpfe und einen eindeutig erkannten Submit-Knopf außerhalb des Eingabeformulars. Ein erneuter Klick in Qt kann nach `send_unavailable` einen neuen Claim anfordern, weil Brave bei diesem Status keinen Sendeklick ausgeführt hat. CI-Antworten sind je ermitteltem GitHub-`run_attempt` eindeutig.

Ein verkürzter Folgeauftrag kann als `direct_follow_up` gespeichert werden. Erfordert die neue Antwort die Überwachung desselben zuvor freigegebenen Runs im selben Chat, prüft der Worker dessen Status erneut. Ein neuer Folgeauftrag erlaubt genau eine zusätzliche Antwort. Ein erneutes Ereignis für dieselbe Nachricht erzeugt keinen zweiten Versand.

„Wiederholen“ erbt einen CI-Auftrag aus der unmittelbar vorangehenden Folge von Beiträgen zum selben Run. Ein aktueller offener Vorschlag kann wieder aufgenommen werden, wenn der Worker seine Browser-Beobachtung bereits gespeichert hat und Chat, Dokument, Nachrichtenfassung sowie Autoantwort-Opt-in noch übereinstimmen.

Ein kombinierter Nutzerauftrag zur Erstellung und Überwachung einer CI kann den neu belegten Run direkt aufnehmen. Die Kurzantwort wird erst aus dem bestätigten Abschluss der GitHub-API abgeleitet. Eine Ergebnisprognose aus der Assistentenantwort ist dafür unwirksam.

Ein eindeutig offener Implementierungsschritt kann ein unzutreffendes `USER_INPUT_REQUIRED` des Modells zu `CONTINUE_REQUIRED` korrigieren. Der Worker übernimmt den belegten Schritt aus der Assistentenantwort und verwirft die vom Modell abgeleitete Eingabe. Erkannte Rückfragen, Freigaben, laufende Checks und ausführbare Befehle sperren diese Korrektur. Technische Kennungen und die Bestätigung einer Zeitplangeneration in der beschriebenen Implementierung können Teil des Zwischenstands sein. Die bestehende Outbox prüft weiterhin Opt-in, erfassten Abschluss, Antwortfassung und Schleifenschutz.

Bridge 0.2.6 erhält zusätzlich belegte GitHub-Links auf Pull Requests und deren Checks. Bei einem CI-Wartehinweis ohne ausführbaren Befehl zeigt die GUI den PR-Wartezustand und öffnet die belegte Checks-Seite. Die Freigabe für die Überwachung eines einzelnen Runs setzt weiterhin dessen eindeutige Run-URL voraus.

Bridge 0.2.7 entfernt den von ChatGPT angehängten Parameter `utm_source=chatgpt.com` von exakten PR-, Checks- und Run-Links. Ein Auftrag wie „CI-Workflow überwachen“ mit einem eindeutigen PR-Link und ohne konkreten Run führt direkt zur Checks-Ansicht des PR. Die allgemeine Actions-Übersicht eines Repositorys liefert keine Run-ID.

Eine ausdrückliche Aufforderung zur Farbmeldung mit CI- oder PR-Bezug ergibt `WAIT_GITHUB_ACTIONS`. Bei einem PR ohne belegte Adresse zeigt der Worker die fehlende Zuordnung an. Bestehende Fehlklassifikationen der aktuellen vollständig erfassten Antwort können beim nächsten Sync korrigiert werden. Eine Farbantwort benötigt das verifizierte Ergebnis eines eindeutig zugeordneten GitHub-Runs.

Bridge 0.2.8 erfasst auch Repository-Actions-Links, deren sichtbarer Linktext eine PR-Nummer nennt. Bei eindeutiger Zuordnung bildet der Worker daraus die PR-Checks-Adresse. Mehrere verschiedene PR-Zuordnungen bleiben offen. Die Actions-Übersicht enthält weiterhin keine Run-ID.

Mit Bridge 0.2.9 bleiben diese Links auch im Fallback für Antworten ohne erkannten Markdown-Container erhalten. Ein neu erfasster Link der aktuellen bereits als PR-CI klassifizierten Antwort kann beim Sync eine PR-Checks-Ansicht für ihre neue Textfassung erhalten. Dieser Pfad erzeugt kein neues Abschlussereignis.

Bridge 0.2.10 speichert Aktivierungen als Paare aus Tab-ID und Konversation in `chrome.storage.local` unter `activeTabs`. Ein vorhandener Eintrag aus dem Sitzungsspeicher wird bei der ersten Initialisierung übernommen. Das Popup verwendet `ACTIVE_ENABLE` für den aktuellen Tab. Die Wiederaufnahme prüft weiter Tab und Konversation.

Für eine aktuelle CI-Farbmeldung fragt der Worker bei aktiviertem Chat-Opt-in den belegten Pull Request per fest definierter, lesender GraphQL-Abfrage über die GitHub-CLI ab. Der Commit der Checkliste muss mit dem PR-Head übereinstimmen. Der Worker speichert Einzelchecks und Gesamtergebnis. Die Farbmeldung ist pro Konversation, PR und Commit eindeutig. Alte Einträge vom Typ `direct_pull_request` verwenden weiter ihre gespeicherte Run-Zuordnung. Aus einer bereits erfassten Nachricht entsteht kein neuer Abschlussmarker. `--manual-github` deaktiviert den automatischen Pfad.

Ein eindeutiger Run-Link in derselben aktuellen Antwort mit einer ausdrücklichen Farbaufforderung kann bei aktivem Chat-Opt-in ebenfalls automatisch überwacht werden. Die vorhandene Farbantwort kann auf eine vorherige Fortsetzung mit „Weiter“ folgen. Auf „Weiter“ folgt kein weiteres automatisches „Weiter“, und auf „grün“ oder „rot“ folgt keine weitere automatische Kurzantwort.

Ein klarer CI-Abschlussbericht mit einem noch offenen Entwicklungsschritt wird als **Dann weiter** angezeigt. Der Link aus dem Abschlussbericht zählt nur als Rückblick, wenn danach ein neuer CI-Auftrag genannt wird. Ein gespeicherter, noch unbestätigter Überwachungsvorschlag für den aktuellen Abschlussbericht kann beim nächsten Sync korrigiert werden. Eine ausdrücklich erteilte Run-Freigabe bleibt maßgeblich.

## Lokale Workbench-API

`/workbench/api` verlangt das flüchtige Bearer-Token aus dem lokalen Startlink. `GET /overview` liefert Chats, aktuelle und ältere Hinweise, CI-Ergebnisse und Zustellbelege sowie SSH-Zielaliase. `GET /chats/{tab_id}/{conversation_id}` liefert die letzte Antwort, den Chatverlauf und einen gegebenenfalls verfügbaren Kurzvorschlag. `POST /chats/{tab_id}/{conversation_id}/action` akzeptiert `analyse`, `watch_ci` und `send_reply` zusammen mit Nachrichten-ID und SHA-256. `watch_ci` verlangt die angezeigte Run-URL. `send_reply` verlangt den unveränderten Kurzvorschlag. Bei geänderter Antwort oder abweichender Zuordnung folgt HTTP 409. `POST /chats/{tab_id}/{conversation_id}/auto-reply` ändert die Einstellung des zugeordneten Chats. `POST /pending/{task_id}/ack` und `POST /pending/ack` markieren ausgewählte Hinweise als gesehen.

Ein strukturierter `ssh_batch` in der aktuellen abgeschlossenen Antwort kann im Chat-Detail erscheinen. Der v1-Parser prüft ihn gegen die lokale Zielliste. Die Vorschau meldet `batch_sha256` gemäß dem v1-Digest und `answer_sha256` über den synchronisierten Antworttext. Beide Digests und die Risikostufen sind Prüfwerte. Die Workbench erzeugt keine LIVE-Freigabe-ID und schreibt keinen LIVE-Eintrag.

Ein erkannter ZFS-Lesebefehl in einem gewöhnlichen Befehlsblock erscheint im Chat-Detail mit `ssh.advisory: true`, Originaltext und lokaler Risikoeinstufung. Dieser Vorschautyp enthält keine Batch-Prüfsumme oder Simulationsaktion.

Mit `--ssh-test` steht ein separates synthetisches Ziel `ssh-test` zur Verfügung. `POST /chats/{tab_id}/{conversation_id}/ssh-test` erwartet Nachrichten-ID, Nachrichten-SHA-256 und den angezeigten Batch-SHA-256. Der bestehende Offline-Simulator verarbeitet ausschließlich `uptime`, `df -h`, `free -h` und `zfs list` als Schlüssel für feste Testdaten. Die Bestätigung gilt für dieses Testjournal und die aktuelle Nachrichtenfassung. Das Resultat trägt `mode: "MOCK_ONLY"`.

Der lokale CLI-Verbindungstest `worker.ssh_zpool_probe` gehört nicht zum HTTP- oder Chat-Protokoll. Die Workbench zeigt nur den Terminal-Einstieg. Dadurch gehen Sudo-Eingabe und Probeausgabe direkt an das interaktive Terminal.

Bei konfigurierten Live-Diagnosezielen enthält das aktuelle Chat-Detail passende `diagnostic_commands` und die verfügbaren Ziele. `POST /chats/{tab_id}/{conversation_id}/ssh-diagnostic` verlangt Nachrichten-ID und -SHA, Befehls-ID, Zielalias und eine einmalige Bestätigungs-ID für diese Worker-Sitzung. Ein nur für die Ausführung benötigtes Sudo-Passwort wird kurzzeitig im lokalen Request übertragen. Der aktuelle Ursprung wird vor und nach der Ausführung geprüft. Die Route liefert reinen Text. Sie erzeugt keinen Outbox-Eintrag. Erst `POST /chats/{tab_id}/{conversation_id}/draft` übernimmt den bearbeiteten Text als `AWAITING_APPROVAL`. Der bestehende Bridge-Ablauf bestätigt die Zustellung.

