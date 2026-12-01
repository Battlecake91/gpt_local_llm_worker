# GPT Local LLM Worker

Local Brave/Chromium extension and Python worker for observing completed ChatGPT responses, classifying them with Ollama, and executing explicitly approved SSH command batches.

Die [Entwicklungsmeilensteine und die automatisierte Browser-Abnahme](docs/development.md) beschreiben den gemeinsamen Test von Bridge, Worker und Zustellbeleg.

## Architecture
- Brave MV3 extension: observe the ChatGPT Stop button transition and capture only newly completed assistant messages.
- Local FastAPI service bound to 127.0.0.1, with persistent SQLite queue and audit trail.
- Ollama model configurable; initial benchmark candidate: qwen3:4b for a 6 GB VRAM GPU.
- Explicit JSON command envelopes only. No free-text command extraction in v1.
- SSH executor with host allowlist, pinned host keys, least-privilege credentials, per-batch human approval.
- Side panel: status, pending approvals, execution output and failures.
- After an approved batch completes, automatically submit its bounded, sanitized result to the originating ChatGPT conversation.

## State
The Brave bridge has been smoke-tested in both directions using the isolated mock worker. No live SSH execution, operator-approval UI or real auto-send is deployed.

See [architecture](docs/architecture.md), [security](docs/security.md), [protocol](docs/protocol.md), and [AGENTS.md](AGENTS.md).


## Brave bridge implementation (feature/brave-chat-bridge)
A testable MV3 bridge is implemented in `extension/`, with an isolated FastAPI mock in `mock/backend.py` and Node/Python tests in `tests/`. This is **not** a deployed SSH worker: Ollama, approval UI, persistent production queue and executor are still separate planned components. The side panel currently shows bridge status, not SSH approval controls. An isolated SSH JSON validator and durable SQLite approval state ledger now exist in `worker/`, but are **not connected to a production executor**.

Install the test extra and run both test frameworks from the repository root:
```bash
python -m pip install -e ".[test]"
node --test tests/*.cjs
python -m pytest -q
```

Some legacy tests in `tests/test_contracts.py` are `pytest` functions with a `tmp_path` fixture; `unittest discover -p 'test_*.py'` is **not** the full Python test runner and fails to import that module if `pytest` is absent. Use `pytest` to collect both the legacy test functions and the newer `unittest.TestCase` suites.

See [installation and mock smoke test](INSTALL.md), [bridge API contract](docs/bridge-protocol.md), and [live-test status](docs/work-in-progress/brave-chat-bridge.md). Brave has been tested live for completed-reply capture and STAGE_ONLY text insertion. Real SSH execution and auto-send have **not** been authorized or tested. Auto-send now rejects claims without a matching immutable SSH job/command/result/origin binding; the mock cannot grant genuine human approval.

## SSH-Review im Brave-Panel (nur Mock)

Das Seitenpanel enthält inzwischen einen eingeklappten Bereich für vollständige SSH-Auftragsvorschläge. Ein aktivierter Mock-Worker kann streng validierte `kind:"ssh_batch"`-Antworten mit konfigurierter Host-Allowlist in SQLite als `PROPOSED` speichern. Bestätigung und Ablehnung erfolgen nur per Panel-Aktion und werden vom Backend anhand Origin und Approval-Digest geprüft. **Dies ist keine produktive SSH-Freigabe:** Weder Executor noch automatische ChatGPT-Übertragung werden durch `APPROVED_FOR_MOCK_REVIEW` aktiviert. Anleitung: [INSTALL.md](INSTALL.md#mock-ssh-aufträge-im-seitenpanel-prüfen-ohne-ausführung).

## Offline SSH Fixture-Simulation

Unter `worker/mock_executor.py` liegt ein ausdrücklich nicht-netzwerkfähiger Executor für bereits genehmigte Testaufträge. Er validiert den kompletten gespeicherten Befehls-Digest erneut, erzeugt nur statische `MOCK ONLY`-Ausgaben, setzt Timeouts lediglich als Testkennzeichen, begrenzt UTF-8-Output und verhindert Wiederausführung nach Erfolg/Fehler/Absturz. Kein SSH-Client, keine realen Befehle, kein Auto-Send. Siehe [Windows-Demo](INSTALL.md#bereits-freigegebenen-ssh-auftrag-offline-simulieren) und `tests/test_mock_executor.py`.

## Gespeicherte Mock-Resultate im Brave-Seitenpanel

Der eingeklappte Abschnitt **Simulierte SSH-Ergebnisse** zeigt fertig persistierte `MOCK_ONLY`-Resultate ausschließlich lesend: Auftrag, Originalchat, Host, Status, Command-IDs, Exitcodes, Timeout-/Trunkierungskennzeichen sowie stdout/stderr. Ein authentifizierter GET-Endpunkt liest SQLite, das Background-Script akzeptiert die Abfrage ausschließlich aus der vertrauenswürdigen Panel-Seite, und die UI setzt Output nur als Text. Weder erneute Ausführung noch Auto-Send werden durch das Anzeigen ausgelöst. Anleitung: [INSTALL.md](INSTALL.md#gespeicherte-mock-ergebnisse-im-brave-seitenpanel-anzeigen).

### Vorbereitung eines echten SSH-Transports

`worker/ssh_transport.py` definiert eine OpenSSH-Komponente mit fest konfiguriertem Ziel, Prüfung des vollständigen öffentlichen Hostschlüssels, Prozess-Timeout und kombinierten Ausgabelimits für den nicht interaktiven Transport. Die [lokale ZFS-Verbindungsprobe](#erster-ssh-verbindungstest-mit-sudo) verwendet dieselben Host-Pinning- und Argumentfunktionen mit einem interaktiven Terminal. Der allgemeine Transport bleibt von Chatfreigaben und automatischem Versand getrennt. Die Fake-Runner-Vertragstests liegen unter `tests/test_ssh_transport.py`.

### Approval-to-Transport Offline-Vertrag
`worker/execution_coordinator.py` verbindet den vorhandenen Approval-Store testweise mit einem **ausschließlich simulierten** Transport. Er erzwingt erneut den vollständigen Digest, genau einen RUNNING-Claim, Stop-on-Failure und UNKNOWN nach unklarem Fehler. Er ist absichtlich **nicht** mit Brave, FastAPI, CLI oder OpenSSH verbunden; eine Mock-Freigabe und eine leicht konstruierbare Fixture-Marke sind keine produktive Autorisierung. Offline-Tests: `py -m pytest -q tests/test_execution_coordinator.py`.

### LIVE-Freigabedomäne (weiterhin deaktiviert)
`worker/live_approval.py` führt ein unabhängiges, unveränderliches LIVE-Vorschlagsjournal ein. Es ist an keine UI, API oder CLI angeschlossen; `approve` und `claim_execution` sind bewusst gesperrt. Die bisherigen `MOCK`-Freigaben werden nicht übernommen. Offline-Vertragstests: `py -m pytest -q tests/test_live_approval.py`.

### Betreiber-Authentifizierung (Offline-Vertrag)
`worker/operator_auth.py` enthält eine isolierte scrypt-Passwortprüfung mit kurzlebigen, nur einmal verwendbaren und auf Auftrag/Ziel/Chat gebundenen Tickets. **Nicht angeschlossen** an UI, API oder LIVE-Approval; keine echten SSH-Verbindungen. Tests: `py -m pytest -q tests/test_operator_auth.py`.

### Offline LIVE-Freigabe mit Audit
`worker/offline_live_gate.py` verbindet Betreiber-Einmaltickets mit dem separaten LIVE-Journal und schreibt Freigabe plus Audit atomar in SQLite. Nur direkter Offline-Python-Bibliotheksaufruf, keine API/CLI-/Brave-Verbindung und ausdrücklich **keine SSH-Ausführung**. Test: `py -m pytest -q tests/test_offline_live_gate.py`.

### Betreiber-Zugangsdaten dauerhaft ablegen (Offline-Baustein)
`worker/operator_credentials.py` hält einen gesalzenen Passwortverifikator dauerhaft vor, ohne Klartextpasswort. Windows nutzt benutzergebundene DPAPI-Verschlüsselung, Linux private Dateirechte. Es gibt bewusst **noch keinen** Installations- oder Anmelde-Endpunkt; auch diese Ablage aktiviert keinen LIVE-SSH. Isolierte Tests: `py -m pytest -q tests/test_operator_credentials.py`.

### Persistente Login-Sperre
`worker/operator_rate_limit.py` ergänzt einen ausschließlich lokalen, SQLite-basierten Verifikations-Wrapper. Nach fünf falschen Passworteingaben bleibt eine 60-Sekunden-Sperre auch bei einem Worker-Neustart erhalten. Der Wrapper besitzt **keinen** Login-Endpunkt, und keine SSH-Ausführung wird freigegeben. Tests: `py -m pytest -q tests/test_operator_rate_limit.py`.

### Offline-Betreiberanmeldung mit persistenter Sperre
`worker/trusted_operator_flow.py` stellt die lokalen Credential-, Rate-Limit- und LIVE-Audit-Komponenten zu einer fail-closed Offline-Freigabe zusammen. Keine UI oder API schaltet echte SSH-Befehle frei. Vertragstest: `py -m pytest -q tests/test_trusted_operator_flow.py`.

### Lokaler LIVE-Freigabedialog (vorbereitet, keine SSH-Ausführung)
`worker/operator_review.py` kontrolliert, dass der Betreiber alle Befehle mit ihrem genauen Inhalt, den vollständigen SSH-Zielinformationen und den Ursprungschat prüfen kann. Ein separat startbares `worker/operator_review_gui.py` enthält einen lokalen Tkinter-Prüfdialog (Checkbox und Passwort). Er benötigt bereits vorhandene LIVE-Vorschläge, Betreiber-Credentials, Rate-Limit-DB und eine explizite lokal verwaltete Host-Allowlist; es gibt noch keinen Enrollment-/Vorschlagsimport-Weg für den Produktiveinsatz. **Keine Brave-/HTTP-Verbindung, keine SSH-Ausführung und kein Auto-Send.** Headless-Tests: `py -m pytest -q tests/test_operator_review.py tests/test_operator_review_gui.py`.

### Windows GUI-Smoketest ohne SSH
Der explizite lokale Test `py scripts/operator-review-gui-smoke.py` erstellt **ausschließlich temporäre synthetische** LIVE-Aufträge, Hostnamen unter `example.invalid`, scrypt-Credentials und die lokale Sperrdatenbank. Auf Windows läuft die Credential-Fixture durch echte benutzergebundene DPAPI. Das Fenster zeigt vollständige Befehle; der Benutzer kann `Abbrechen` wählen oder Checkbox und das im Terminal gedruckte **synthetische Testpasswort** verwenden. Nach dem Schließen wird intern kontrolliert, ob eine freigegebene Fixture exakt einen Audit-Eintrag hat; dann werden alle Testdateien entfernt. Kein SSH-Transport, keine Brave-/HTTP-/ChatGPT-Interaktion, keine realen Hosts. Für Headless-Tests: `py -m pytest -q tests/test_operator_gui_smoke.py`. Dieser Test darf nicht als Freigabe des produktiven LIVE-SSH-Modus verstanden werden.

### Betreiberkonto lokal einrichten (manuelle Offline-Einrichtung)
`py -m worker.operator_setup --state-dir "C:\\Users\\<Benutzer>\\AppData\\Local\\gpt-local-llm-worker\\operator" --operator-id local-operator` legt nach **interaktiver Passworteingabe und Bestätigung** erstmalig `operator-credential.json` und `operator-rate-limit.sqlite3` an. Das Verzeichnis muss einen absoluten Pfad besitzen, und bestehende Credentials/Rate-Limit-Daten werden niemals überschrieben. Unter Windows schützt DPAPI den gespeicherten scrypt-Verifikator im aktuellen Windows-Benutzerkontext; Windows-Dateisystem-ACLs bleiben separat zu prüfen. Das Passwort darf nicht über CLI-Argumente, Environment oder Brave übergeben werden. Das lokale Enrollment richtet **keinen Host**, keinen produktiven LIVE-Auftrag, keinen Browser-Endpunkt und **keine SSH-Ausführung** ein. Test: `py -m pytest -q tests/test_operator_setup.py`.

### SSH-Host-Allowlist lokal anlegen (noch keine SSH-Ausführung)
`py -m worker.operator_hosts --targets ABSOLUTE_JSON_DATEI --alias HOST_ALIAS --hostname HOSTNAME --port 22 --username SSH_BENUTZER --host-key-file ABSOLUTE_PUBLIC_KEY_DATEI --fingerprint SHA256:...` erstellt **nur eine neue**, separat verwaltete Host-Allowlist. Für `--host-key-file` wird der öffentliche SSH-**Host**key des Servers verlangt, **kein Benutzer-/Privatschlüssel**. Den Fingerprint zuvor unabhängig am vertrauenswürdigen Server-Terminal beziehungsweise an der Serverkonsole prüfen (z. B. `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256`). `ssh-keyscan` allein authentifiziert den Host nicht. Die erwartete Fingerprint-Zeichenfolge ist ein notwendiger, vom Betreiber separat überprüfter Eingabewert; der Worker kann die Vertrauenswürdigkeit der Quelle nicht selbst beweisen. Bei Abweichung, fehlendem Schlüssel oder bestehender Allowlist: Abbruch ohne Überschreibung. Die v1-Einrichtung legt bewusst **einen** Host an; weitere Hosts erfordern eine separat abgesicherte Update-Funktion. Kein Netzwerkzugriff, kein SSH-Test, keine Browser-Integration und kein Aktivieren des LIVE-Executors.

### Bestehende OpenSSH-Aliase `nas`, `backup-nas`, `vserver` offline übernehmen
`worker/operator_ssh_import.py` verwendet nur `ssh -G ALIAS` und `ssh-keygen -F HOSTNAME`. Das liest lokale Konfiguration und `known_hosts`, **ohne** Verbindungsaufbau. Für alle drei Ziele müssen zuerst die jeweiligen `SHA256:`-Hostkey-Fingerprints über einen zweiten vertrauenswürdigen Kanal an der Serverkonsole bestätigt werden; `known_hosts` allein ist nicht ausreichend. Importbeispiel: `py -m worker.operator_ssh_import --targets ABSOLUTER_PFAD_ZU_targets.json --nas-fingerprint SHA256:... --backup-nas-fingerprint SHA256:... --vserver-fingerprint SHA256:...`. Importiert werden die effektiven Hostnamen, SSH-Benutzer, Ports und die bekannten öffentlichen ED25519-Hostkeys; nur bei drei korrekten Verifizierungen entsteht die neue Allowlist. Die bestehenden SSH-`IdentityFile`-Pfade bleiben in `~/.ssh/config` und werden **nicht** kopiert oder in der LIVE-Review-Allowlist abgelegt. Der spätere SSH-Transport ist weiterhin getrennt und nutzt diese Aliase noch nicht; eine sichere Schlüsselpfadbindung für den Executor ist eine gesonderte Aufgabe. Bestehende `targets.json` wird niemals überschrieben; kein SSH-Befehl wird ausgeführt.

### Bridge → LIVE-Proposal → lokaler Freigabedialog (explizites Opt-in, OHNE SSH)
`worker/live_capture_api.py` implementiert einen **separaten**, manuell startbaren Loopback-FastAPI-Eingang auf dem bestehenden `POST /api/bridge/v1/captures`-Transport. Er wird nicht vom Mock-Startskript geladen. Er verlangt ein eigenes zufälliges Token (`BRIDGE_LIVE_TOKEN`, mindestens 32 Zeichen, nicht das Mock-Token), die exakte Extension-Origin und die bereits lokal hinterlegte `targets.json`. Captures werden per `message_id` in SQLite dedupliziert; allgemeiner Antworttext wird nicht gespeichert, sondern nur sein SHA-256. Ausschließlich syntaktisch gültige `ssh_batch`-Nachrichten für erlaubte Ziele werden mit Befehlen, Digests und Browser-Ursprung in `live_proposals` gespeichert. Die Speicherung erfolgt mit dem Capture-Record atomar. Ein Request-ID-Konflikt wird abgewiesen.

**Kein** POST zum Approve/Reject, kein SSH-Executor, keine Outbound-Queue und kein Auto-Send existieren in dieser API. Die noch als *Mock* beschriftete Brave-Panel-Freigabe zeigt deshalb bei diesem Backend keine LIVE-Proposals an. Offene LIVE-Aufträge sind ausschließlich per `py -m worker.live_review_launcher --state-dir ABSOLUTER_OPERATOR_PFAD --live-db ABSOLUTER_SQLITE_PFAD --list` einsehbar. Mit `--request-id ID` wird der bereits vorhandene lokale GUI-Prüfdialog für diesen Auftrag gestartet; nur dort kann der Betreiber nach vollständiger Kontrolle mit seinem lokalen Passwort die Freigabe/Audit-Aufzeichnung erzeugen. Eine solche Freigabe führt nichts aus. `tests/test_live_capture_api.py` und `tests/test_live_review_launcher.py` decken den isolierten Vertrag ab.

Zum expliziten manuellen Test (nicht parallel zum Mock-Backend auf Port 8765) in PowerShell:
```powershell
$operator = Join-Path $env:LOCALAPPDATA 'gpt-local-llm-worker\\operator'
$rng = [Security.Cryptography.RandomNumberGenerator]::Create()
$bytes = New-Object byte[] 32
$rng.GetBytes($bytes)
$rng.Dispose()
$env:BRIDGE_LIVE_TOKEN = ([BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant()
py -m worker.live_capture_api --db (Join-Path $operator 'live-proposals.sqlite3') --targets (Join-Path $operator 'targets.json') --extension-origin 'chrome-extension://fmgkolabjpmlinbnofiidaggejfhpjpj'
```
Den neuen Token über die Brave-Seitenleiste als Worker-Token konfigurieren, nur lokal verwenden und niemals in Chat/Logs posten. Nach dem Test das bisherige Mock-Token in der Extension wiederherstellen, sofern Mock-Betrieb gewünscht. Anschließend können offene Vorschläge über `worker.live_review_launcher` angezeigt werden. Ein echter Browser-End-to-End-Test dieser opt-in API ist noch nicht durchgeführt; er erfordert die ausdrückliche Aktion des Betreibers.

### Verpasste ChatGPT-Antwort bewusst übernehmen
Die Seitenleiste bietet neben **Vorhandene Antwort lokal prüfen** nun **Aktuelle Antwort bewusst übernehmen**. Dieser Knopf wird ausdrücklich lokal vom Betreiber betätigt; der vertrauenswürdige Panel-Absender wird im Background-Script geprüft. Die Content-Schicht liest ausschließlich die letzte Assistant-Antwort des aktiven `https://chatgpt.com/c/...`-Tabs, verlangt eine nicht laufende Generierung, die letzte Turn-Rolle `assistant` und zweimal über mindestens 700 ms unveränderten Antworttext. Danach erzeugt sie dieselbe `message_id` und dasselbe `/captures`-Protokoll wie die automatische Erkennung. Die Übernahme bedeutet nur Erfassung und **keine SSH-Freigabe, keine Ausführung, keinen automatischen Versand**. Der Knopf **Jetzt synchronisieren** überträgt nur bereits eingereihte Captures und löst selbst keine erneute Antworterkennung aus. Für über einen Reload erneut eingereichte identische Captures akzeptiert die LIVE-API abweichende `observed_at`-Zeitpunkte bei unverändertem Inhalt/Chat/Tab als Duplikat. Die LIVE-API muss nach dem Update neu gestartet werden; die Erweiterung unter `brave://extensions` neu laden.

### Mehrere ChatGPT-Tabs gezielt auswählen (2026-11-23)
Im Brave-Seitenpanel unter **Letzte Antwort** lassen sich über **Tabs aktualisieren** alle erreichbaren ChatGPT-Konversationen (normale `/c/...` und Projekt-Chats `/g/g-p-.../c/...`) auflisten. Der Betreiber wählt den gewünschten Tab explizit im Dropdown aus und verwendet danach **Vorhandene Antwort lokal prüfen** oder **Aktuelle Antwort bewusst übernehmen**. Ist nur eine Konversation geöffnet, wird sie vorausgewählt; bei mehreren Tabs ist eine bewusste Auswahl erforderlich. Vor jeder Aktion prüft das Background-Script die aktuelle Tab-ID und Konversations-ID erneut und lehnt geschlossene oder inzwischen navigierte Tabs ab. Die Tab-Liste und die manuelle Übernahme sind nur aus dem vertrauenswürdigen Erweiterungs-Panel zugänglich; es gibt keine Browser-Freigabe für SSH. Tests: `tests/test_background.cjs`. Nach `git pull` die Erweiterung in `brave://extensions` neu laden.

## Ollama Phase 1 (Opt-in, ohne SSH-Ausführung)

Normale ChatGPT-Antworten mit vollständigen `bash`-/`sh`-/`shell`-/`console`- oder unbeschrifteten Codeblöcken sowie expliziten `$ befehl`-Terminalzeilen können nun optional vom lokalen Ollama klassifiziert werden. Das Modell darf **nur unveränderte vollständige Codeblöcke** übernehmen; ein erfundener, veränderter oder nicht allowlisteter Auftrag wird abgewiesen. Unklare Ziele erzeugen keinen LIVE-Batch. Risikobewertung und Befehle werden ausschließlich für die spätere Prüfung persistiert. **Keine automatische Freigabe, keine SSH-Ausführung, kein Auto-Send.**

Kopiere `config/ollama-profiles.example.json` in ein lokales, zugriffsgeschütztes Verzeichnis außerhalb des Repositories, passe aktive Modelle/Server an und starte den bereits bestehenden separaten LIVE-Capture-Server mit dem zusätzlichen Argument `--ollama-profiles ABSOLUTER_PFAD`. Ohne dieses Argument arbeitet er weiter mit dem bisherigen JSON-Parser. Bearer-Authentifizierung bleibt unverändert. Optional: `auth_env` verweist auf den Namen einer ausschließlich lokal gesetzten Token-Umgebungsvariablen.

Token-geschützte Endpunkte: `GET /api/bridge/v1/ollama/profiles`, `POST /api/bridge/v1/ollama/select` mit `{"name":"local"}`, `GET /api/bridge/v1/ollama/models` (Verbindungstest/Modellliste), `GET /api/bridge/v1/ollama/suggestions` (bis zu 50 aktuelle Vorschläge). Die Konfiguration wird pro Anfrage neu geladen; Profilwechsel erfordert keinen Worker-Neustart. Für die Folgephasen fehlen die Panel-Steuerung und automatische Risikofreigabe. Siehe `docs/work-in-progress/ollama-phase1-20261123.md`.


## Neue aktive Chat-GUI mit Ollama-Aufgaben (Phase 2)

Der **separate, in Brave live geprüfte** Pfad `extension-active/` → `src/worker/chat_sync.py` → `src/worker/chat_sync_gui.py` arbeitet unabhängig vom alten SSH-zentrierten `extension/`-Bridge-Protokoll.

### Lokale Weboberfläche und SSH-Prüfmodus

Die **Übersicht** zeigt offene Eingaben und Prüfungen mit Chat-Namen, Eingabeart und konkreter Anforderung. Die CI-Karte zeigt laufende und abgeschlossene GitHub-Runs. Im jeweiligen Chat stehen die aktuelle Aufgabe und ihre nächste Aktion oben. Die letzten 20 Nachrichten lassen sich bei Bedarf einblenden.

Beende zuerst den laufenden Worker. Starte die Weboberfläche mit der vorhandenen Bridge-Kopplung und öffne den im Terminal ausgegebenen Link.

```powershell
py -m pip install -e .
py -m worker.chat_web
```

Für Windows-Desktop-Benachrichtigungen verwende stattdessen `py -m worker.chat_sync_gui --web` und klicke auf **Weboberfläche öffnen**. Die Qt-Oberfläche bleibt in diesem Modus für Entwürfe, Autoantwort-Einstellungen und Benachrichtigungen verfügbar. Beide Startvarianten verwenden dasselbe Chat- und CI-Register. Starte jeweils nur eine Variante auf Port 8766. Für die Rückkehr zur reinen Desktop-Oberfläche starte den Worker wieder mit `py -m worker.chat_sync_gui`.

Hänge zum Start `--targets "C:\Pfad\zu\targets.json"` an, um eine vorhandene lokale SSH-Zielliste zu laden. Für eine neue Zielliste prüfst du den öffentlichen SSH-Hostschlüssel zuerst unabhängig und verwendest dann die [lokale Einrichtung](#ssh-host-allowlist-lokal-anlegen-noch-keine-ssh-ausführung). In einem synchronisierten Chat zeigt ein [strukturierter SSH-Batch](docs/protocol.md#message-protocol-v1) in der letzten abgeschlossenen Antwort die **SSH-Vorschau** mit Ziel, Fingerprint, Befehlen, Zeitlimits und Risikostufen. Öffne **Prüfsummen**, um Batch und Nachrichtenfassung nachzuvollziehen. Die Vorschau arbeitet offline und speichert keine Freigabe. Der vorbereitete lokale Prüfdialog lässt sich mit `py scripts/operator-review-gui-smoke.py` anhand eines synthetischen Auftrags prüfen. Die Kopplung an einen produktiven Transport und die Live-Abnahme eines Zielsystems stehen separat aus.

### SSH-Probe im Testchat

Starte den Worker mit `py -m worker.chat_sync_gui --web --ssh-test` oder `py -m worker.chat_web --ssh-test`. Öffne einen neuen ChatGPT-Chat, aktiviere ihn in der Bridge und kopiere aus **SSH-Vorbereitung → SSH-Testmodus** den Testprompt in den Chat. Er fordert einen JSON-Auftrag für das synthetische Ziel `ssh-test` mit `uptime`, `df -h`, `free -h` und `zfs list` an. Für den Testmodus brauchst du keine eigene Zielliste oder SSH-Anmeldung.

Wähle den Testchat in der Weboberfläche und klicke nach der Vorschau auf **Probe simulieren**. Für dieselbe Antwort im selben Tab bleibt das Ergebnis im separaten Testjournal erhalten. Ein neuer Versuch beginnt mit einer neuen Chat-Antwort. Die Ausgaben stammen aus festen Testdaten. Starte den Worker wieder ohne `--ssh-test`, um den Testmodus auszuschalten.

Bekannte lesende Formen von `zfs list` und `zpool status` erscheinen auch aus normalen Chat-Antworten direkt in der **SSH-Vorschau**. Eine erkannte Abfrage mit `sudo` oder `doas` zeigt mittleres Risiko und benennt die erhöhten Rechte. Zum Simulieren von `zfs list` verwendest du den strukturierten Testauftrag mit Ziel `ssh-test`.

### Erster SSH-Verbindungstest mit Sudo

Wenn `nas` bereits als OpenSSH-Alias eingerichtet ist, kannst du den ED25519-Hostschlüssel aus `known_hosts` übernehmen. Ermittle zuerst den Fingerprint auf der vertrauenswürdigen NAS-Konsole mit `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256`. Übernimm den ausgegebenen Wert ab `SHA256:`. Der Prüfbefehl vergleicht ihn mit dem Schlüssel in `known_hosts`.

```powershell
$fingerprint = Read-Host 'ED25519-Fingerprint von der NAS-Konsole (SHA256:...)'
$identity = Join-Path $env:USERPROFILE '.ssh\id_ed25519_nas'
py -m worker.ssh_zpool_probe --target nas --identity $identity --host-fingerprint $fingerprint --dry-run
py -m worker.ssh_zpool_probe --target nas --identity $identity --host-fingerprint $fingerprint --execute
```

`--dry-run` prüft die lokale Konfiguration und baut keine Verbindung auf. `--execute` verbindet sich einmalig und führt `sudo -k -- zpool status` aus. Gib das Sudo-Passwort, falls der Server es verlangt, erst bei der Abfrage im Terminal ein. Der Exitcode und die Ausgabe stehen dort. Mit Strg+C kannst du abbrechen. Die Probe endet nach spätestens 120 Sekunden. Der Worker übernimmt weder die Eingabe noch die Ausgabe in den Chat. Der Einstieg steht auch in der Weboberfläche unter **SSH-Vorbereitung**.

Mit einer bereits [eingerichteten Zielliste](#ssh-host-allowlist-lokal-anlegen-noch-keine-ssh-ausführung) kannst du alternativ `--targets` mit deren absolutem Dateipfad angeben. Die Vorschauadressen unter `.invalid` sind für die echte Ausführung gesperrt.

### SSH-Diagnose und Antwortentwurf im Worker

Starte für die bestätigte Live-Diagnose die Weboberfläche mit dem bereits geprüften Fingerprint. Wiederhole `--ssh-live-target ALIAS FINGERPRINT IDENTITÄT` für vorhandene Ziele aus `nas`, `backup-nas` und `vserver`. Jeder Fingerprint muss zum ED25519-Schlüssel des jeweiligen OpenSSH-Alias passen. Der Anmeldeschlüssel muss für diesen nicht interaktiven SSH-Login nutzbar sein.

```powershell
py -m worker.chat_sync_gui --web --ssh-live-target nas $fingerprint $identity
```

Wähle einen synchronisierten Chat. Unter **SSH-Diagnose** stehen der extrahierte Originalbefehl und die Zielauswahl. Unterstützt sind zunächst bekannte lesende Formen von `zpool status` und `zfs list` sowie `uptime`, `df -h` und `free -h`. Bei einem erkannten `sudo` kannst du das Passwort im lokalen geschützten Eingabefeld eingeben. Bestätige den angezeigten Befehl und das Ziel mit **SSH-Befehl ausführen**. Wenn das Ziel ein TTY für Sudo verlangt, verwende bis zur Live-Abnahme weiterhin den Terminaltest.

Das Ergebnis erscheint in **Antwort an ChatGPT** als bearbeitbarer Text. Bei einem vorhandenen Text kannst du die Ausgabe bewusst anhängen. Das Eingabefeld lässt sich auch für eine frei geschriebene Antwort verwenden. Klicke **Entwurf an Bridge übergeben**. Öffne im Zielchat in der Erweiterung **Worker-Entwurf anzeigen** und bestätige den Versand. Der erste Stand überträgt Text. Dateianhänge sind für einen späteren Schritt vorgesehen. Starte zum Abschalten der Live-Diagnose den Worker ohne `--ssh-live-target`.

Auf `feature/ollama-task-classification-20261128` enthält die PySide6-GUI jetzt einen ausschließlich beratenden Ollama-Taskklassifikator und eine Aufgabenansicht. Ein neues abgeschlossenes ChatGPT-Turn wird zusammen mit dem bisher synchronisierten Gesprächskontext klassifiziert. Erkannte Fälle: `NO_ACTION`, `USER_INPUT_REQUIRED`, `WAIT_GITHUB_ACTIONS`, `REVIEW_COMMAND`. Auch `NO_ACTION` und Analysefehler bleiben nachvollziehbar gespeichert. Über **Letzte Antwort jetzt analysieren** lassen sich historische Antworten bewusst testen. Aus dem Modelloutput werden **keine Befehle, GitHub-Aktionen oder Rückmeldungen automatisch ausgeführt**.

Unter Windows mit vorhandener neuer Erweiterung:

```powershell
git fetch origin
git switch feature/ollama-task-classification-20261128
git pull --ff-only
py -m pip install -e ".[gui,test]"
py -m worker.chat_sync_gui --extension-id 'DEINE_AKTUELLE_EXTENSION_ID' # nur einmal zur Speicherung der ID
```

Das lokale Ollama-Profil wird aus `%LOCALAPPDATA%\gpt-local-llm-worker\ollama-profiles.json` übernommen, alternativ über `--ollama-profiles` ausgewählt. Die Erweiterungs-ID und ein lokal zufällig generiertes Entwicklungstoken werden ab dem ersten Start dauerhaft unter `%LOCALAPPDATA%\\gpt-local-llm-worker\\bridge-credentials.json` gespeichert. **Einmalig** nach dem Update das neue Token aus der GUI in die bestehende Erweiterung übertragen. Anschließend genügt `py -m worker.chat_sync_gui` ganz ohne Parameter, Start-Popup oder erneutes Tokenkopieren. Ein ausdrücklich gewünschter Tokenwechsel erfolgt mit `--reset-bridge-token`; das lokal im Benutzerprofil gespeicherte Klartext-Token ist nur für den Entwicklungsbetrieb gedacht. Die bestehende Erweiterung muss für reine Python-Änderungen nicht erneut installiert werden. Siehe [Phase-2-WIP](docs/work-in-progress/ollama-chat-tasks-20261128.md). **Live-Abnahme auf Windows/Brave mit Ollama steht noch aus.**


## GitHub Actions: explizite lesende Run-Überwachung (Entwicklung)

Auf `feature/github-actions-readonly-monitor-20261128` kann die PySide6-GUI konkrete GitHub-Actions-Workflow-Runs beobachten. Rechts eine vollständige URL in der Form `https://github.com/OWNER/REPO/actions/runs/123456789` einfügen und auf **Run überwachen** klicken. Laufende Runs werden ungefähr alle 45 Sekunden geprüft; Abschluss und Ergebnis bleiben in SQLite gespeichert. Der Abschluss kann eine lokale Windows-Benachrichtigung erzeugen. Über **Überwachung beenden** lassen sich einzelne Runs abwählen.

Die Überwachung verwendet ausschließlich GitHub-API-`GET`-Anfragen, und **nur für manuell eingetragene Runs**. Für öffentliche Runs braucht man normalerweise kein Token. Optional kann `GITHUB_TOKEN` vor Start des Python-Prozesses als lokale Umgebungsvariable gesetzt werden. Die Ollama-Klassifikation `WAIT_GITHUB_ACTIONS` startet **nicht** automatisch eine Überwachung, und es gibt noch keine Rückmeldung in ChatGPT.

Der Start bleibt ohne zusätzliche Parameter:

```powershell
git fetch origin
git switch feature/github-actions-readonly-monitor-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```

Für die unveränderte Brave-Erweiterung ist kein Reload und kein neues Pairing-Token nötig. Siehe [WIP-Übergabe](docs/work-in-progress/github-actions-readonly-20261128.md).

## Chat-Aufgabe mit GitHub-Run verbinden (Phase 4)

Der Branch `feature/github-task-linking-20261128` verknüpft `WAIT_GITHUB_ACTIONS`-Aufgaben mit exakt erkannten GitHub-Actions-Run-URLs in der **letzten Assistentenantwort desselben aktiven Chats**. Die Zuordnung wird persistent gespeichert, ist aber zunächst nur ein Vorschlag. Rechts in der PySide6-Aufgabenansicht wird die URL angezeigt. **Vorgeschlagenen Run überwachen** erteilt die einmalige Freigabe für genau diesen Run; erst dann beginnt die bekannte lesende GitHub-Überwachung. Kein Modell kann die Freigabe selbst auslösen.

Bei mehreren verschiedenen Run-Links wird bewusst kein Vorschlag erzeugt. Ein neuer Chat, eine geänderte Antwort oder eine falsche URL verhindert die Freigabe. Der Run-Status und später sein Abschluss sind direkt bei der zugehörigen Aufgabe sichtbar. Das bereits vorhandene manuelle Eintragen von Run-URLs bleibt als Alternative erhalten. Es gibt weiterhin **keine automatische Nachricht an ChatGPT und keine SSH-Ausführung**.

GUI mit dem gespeicherten Entwicklungspairing starten:

```powershell
git fetch origin
git switch feature/github-task-linking-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```

Siehe [Phase-4-WIP](docs/work-in-progress/github-task-linking-20261128.md).

## Ollama wählt GitHub-Workflow-Run aus dem Chatverlauf

Auf `feature/ollama-github-run-selection-20261128` liefert die Ollama-Aufgabenklassifikation neben `WAIT_GITHUB_ACTIONS` zusätzlich ein strukturiertes Feld `github_run_url`. Der Worker ermittelt dafür ausschließlich tatsächlich in den synchronisierten **Assistentenantworten** vorkommende GitHub-Run-Links und übermittelt diese als erlaubte Kandidaten an Ollama. Qwen darf auch einen früheren Run auswählen, auf den sich die **letzte** Antwort bezieht. Bei Unklarheit wird kein Link ausgewählt. Der Server prüft das Modellresultat nochmals und speichert die URL zur zugehörigen Task-ID in SQLite.

Eine erkannte URL wird weiterhin als Vorschlag in der PySide6-GUI angezeigt. **Nur ein ausdrücklicher Klick auf „Vorgeschlagenen Run überwachen“** startet die lesende GitHub-Abfrage. Keine automatische Freigabe, kein SSH und keine ChatGPT-Rückmeldung. Als Fallback wird eine eindeutige exakte Run-URL in der letzten Antwort weiterhin erkannt.

Zum Start mit bestehender gespeicherter Bridge-Konfiguration:

```powershell
git fetch origin
git switch feature/ollama-github-run-selection-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```

Der vorhandene Ollama-Profilpfad und das persistente Entwicklungstoken bleiben bestehen. Siehe [WIP-Dokumentation](docs/work-in-progress/ollama-github-run-selection-20261128.md).

## Übersichtlichere Chat-Aufgaben-GUI (Entwicklung)

Auf `feature/clear-task-workflow-gui-20261128` ist die GUI auf einen Vorgang ausgerichtet: **Chat auswählen → aktuelle Aufgabe prüfen → zugehörigen GitHub-Run freigeben → Ergebnis sehen**. Die Aufgabenliste zeigt nur Entscheidungen des gewählten Chats; der zugehörige Workflow erscheint unmittelbar darunter. Technische Ollama-Details, der vollständige Chatverlauf und die manuelle GitHub-Überwachung sind standardmäßig eingeklappt, bleiben aber erreichbar.

Der Klassifikator akzeptiert nun auch von Ollama als `[Titel](https://github.com/.../actions/runs/ID)` oder in Backticks formatierte GitHub-Run-Links. Er übernimmt ausschließlich tatsächlich im synchronisierten Assistentenverlauf vorhandene Run-URLs. Eine fremde oder erdachte URL bleibt verworfen. **Keine** automatische GitHub-Freigabe, SSH-Ausführung oder Browsernachricht.

Nach dem Update die GUI neu starten und eine bereits klassifizierte Antwort mit vorher verworfenem URL-Vorschlag über **Letzte Antwort neu analysieren** erneut prüfen:

```powershell
git fetch origin
git switch feature/clear-task-workflow-gui-20261128
git pull --ff-only
py -m worker.chat_sync_gui
```

Pairing-Datei, Extension-ID und Entwicklungstoken bleiben unverändert. Weitere Details: [WIP](docs/work-in-progress/clear-task-workflow-gui-20261128.md).

## Arbeitsübersicht 2.0 (fokussierter Windows-GUI-Test)

Der Branch `feature/focused-workflow-dashboard-20261128` macht den Status des aktuellen Chats verständlich: **aktueller Arbeitsvorgang → nächster Schritt → tatsächlicher GitHub-Status**. Der interne Klassifikationsstatus `DONE` ist nicht mit dem Abschluss des GitHub-Workflows gleichzusetzen. Erfolg und Fehlschlag werden nur aus einer bereits freigegebenen und wirklich abgefragten GitHub-Run-Überwachung angezeigt.

Ein zugeordneter GitHub-Run lässt sich mit `Run auf GitHub öffnen` prüfen. **Diesen GitHub-Run überwachen** erscheint nur, wenn die ausdrückliche Freigabe noch erforderlich ist. Historische Aufgaben, Chatvolltext, Diagnosen und zusätzliche manuelle GitHub-Überwachung bleiben zugänglich, sind aber eingeklappt. Die Eingabe von SSH-Befehlen oder automatische Rückmeldungen an ChatGPT sind nicht implementiert.

```powershell
git fetch origin
git switch feature/focused-workflow-dashboard-20261128
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```

**Kontrollmerkmal:** Das Fenster muss sichtbar `Arbeitsübersicht 2.0` anzeigen. Sonst läuft noch eine ältere GUI oder ein anderer Checkout. Keine erneute Bridge-Kopplung erforderlich. Dokumentiert unter [WIP](docs/work-in-progress/focused-workflow-dashboard-20261128.md).

## Prüfkette in der Arbeitsübersicht (Phase Herkunftsnachweis)

Auf `feature/task-provenance-flow-20261128` zeigt die Windows-GUI zu jeder aktuell gewählten Aufgabe direkt im Hauptfenster: **(1)** ursächliche ChatGPT-Antwort samt Originalausschnitt, **(2)** Ollama-Modell und Klassifikationsentscheidung, **(3)** die tatsächliche Quelle des GitHub-Run-Links, **(4)** Freigabestatus der lesenden Abfrage, **(5)** das real beobachtete Ergebnis der GitHub-API. Fehlende Quellen werden ausdrücklich benannt. Ein späterer, nur historisch zugehöriger Workflow wird separat als solcher markiert. Keine automatische Autorisierung und keine SSH-Ausführung.

```powershell
git fetch origin
git switch feature/task-provenance-flow-20261128
git pull --ff-only
git log -1 --oneline
py -m worker.chat_sync_gui
```

Die Ansicht befindet sich im Fenster `Arbeitsübersicht 2.0` unter `WOHER KOMMT DIESER STATUS?`. Details: [WIP-Provenienz](docs/work-in-progress/task-provenance-flow-20261128.md).

## GUI 3.0: Chat → Nachrichten → Analyse / Aktionen

Die Windows-GUI im Branch `feature/chat-message-actions-gui-20261129` entspricht einer direkten, dreigeteilten Navigation. **Links** den Brave-Chat wählen. **In der Mitte** alle synchronisierten Benutzer- und ChatGPT-Nachrichten (mit Rollentyp, Auszug und Analysestatus) einzeln auswählen; darunter steht der vollständige Text genau dieser Nachricht. **Rechts** ausschließlich die zur ausgewählten Nachricht gespeicherte Ollama-Entscheidung, mögliche nächste Aktion und gegebenenfalls der verknüpfte GitHub-Run mit Freigabemöglichkeit und tatsächlichem Status.

Die Zuordnung erfolgt mit unveränderter Task-ID aus `conversation_id`, `message_id` und dem Text-Hash. Historische Antworten sind sichtbar und zeigen vorhandene Analyseergebnisse, werden aber nicht ungefragt neu analysiert. Manuelle Klassifikation und neue GitHub-Run-Freigaben gelten weiterhin **nur für die aktuelle abgeschlossene ChatGPT-Antwort**. Das erneute Auswählen einer anderen Nachricht oder eines anderen Chats darf keine fremde Aktion anzeigen.

Starten mit vorhandener Bridge-Konfiguration:

```powershell
git fetch origin
git switch feature/chat-message-actions-gui-20261129
git pull --ff-only
py -m worker.chat_sync_gui
```

Im Fenstertitel steht zur eindeutigen Kontrolle **Chat → Nachrichten → Aktionen 3.0**. Die bisherige GitHub-Überwachung läuft weiter; keine SSH-Ausführung und kein automatisches Browser-Senden. Siehe [WIP-Dokumentation](docs/work-in-progress/chat-message-actions-gui-20261129.md).

## GUI 3.1 mit strukturierten Aufgaben und manuellem Rückkanal

Der Branch `feature/structured-chat-actions-20261130` erweitert die dreispaltige GUI. **Ausgewählte ChatGPT-Antwort analysieren** funktioniert auch bei älteren, abgeschlossenen Antworten. Neue Abschlüsse werden nach beobachteter Generierung automatisch analysiert. Erkannte Befehle erscheinen vollständig mit Shell-Typ, Ziel und Risiko. Für die Zielzuordnung kann die GUI über `--targets ABSOLUTER_PFAD_ZUR_VORHANDENEN_TARGETS_JSON` die bestehende lokale SSH-Allowlist lesen. Ohne diese Option bleiben SSH-Ziele ungeklärt. Der Worker führt die angezeigten Befehle nicht aus.

### Windows und Brave einrichten

1. GUI schließen, den Feature-Branch auschecken, mit `py -m pip install -e ".[gui]"` installieren und `py -m worker.chat_sync_gui` starten. Die vorhandene lokale Bridge-Konfiguration und SQLite-Datei werden weiterverwendet. Für den ersten Start ohne bestehende Paarung die Erweiterungs-ID mit `--extension-id` angeben und das Bridge-Token aus der GUI einmal in Brave speichern.
2. Unter `brave://extensions` die ausgepackte Erweiterung aus `extension-active/` neu laden oder über **Entpackte Erweiterung laden** hinzufügen. Der Pfad ist vom älteren Verzeichnis `extension/` getrennt. Bei abweichender Erweiterungs-ID die GUI mit der neuen ID starten und die Paarung prüfen.
3. In einem geöffneten Test-Chat die Erweiterung öffnen, den genauen Tab auswählen und **Aktivieren** anklicken. Bestehende Nachrichten werden angezeigt. Ein Reload der Erweiterung erfordert erneutes Aktivieren der gewünschten Tabs.

### Manueller Integrationstest

1. **Befehl.** Im synchronisierten Test-Chat eine PowerShell-Diagnose wie `Get-Service | Where-Object Status -eq Running` und einen Bash-Block mit `uptime`, `free -h` und `systemctl status jellyfin` anfordern. In der GUI die vollständigen Originalblöcke in ihrer Reihenfolge sowie Shell-Typ, Risiko und den Hinweis zur fehlenden Ausführung prüfen. Mit konfigurierter Allowlist zusätzlich den Alias und mit einem fremden SSH-Ziel **ungeklärt** prüfen. Keine Befehle am Ziel ausführen.
2. **GitHub.** ChatGPT um die Überwachung eines realen Test-Runs mit Link bitten. Den erkannten Link prüfen und erst dann **Diesen GitHub-Run überwachen** anklicken. Nach Abschluss den API-Status, die Run-Übersicht und die lokale Benachrichtigung samt Chat- und Nachrichtenbezug prüfen. Ein Neustart soll eine bereits beanspruchte Benachrichtigung nicht wiederholen. Für private Runs braucht der Worker einen lokal verfügbaren `GITHUB_TOKEN` mit Leserechten.
3. **Zwischenstand und Eingabe.** Eine Antwort testen, nach der ChatGPT mit den vorhandenen Informationen weiterarbeiten kann. Danach eine Antwort mit konkret fehlender Freigabe oder Information testen. Die GUI soll im ersten Fall die Fortsetzung anbieten und im zweiten Fall die benötigte Eingabe benennen.
4. **Rückkanal.** Zwei Test-Chats synchronisieren. In der GUI eine Nachricht aus Chat A auswählen und mit **Nachricht an diesen Chat entwerfen** den Text „Manueller Rückkanaltest“ speichern. Im Brave-Popup Chat A wählen, **Worker-Entwurf anzeigen** öffnen, Tab, Chat-ID und Text prüfen und den Text bei Bedarf ändern. Erst **Senden bestätigen** löst den Versuch aus. Ein neuer passender Benutzerbeitrag soll genau in A erscheinen und der Worker soll ihn als bestätigt anzeigen. Mit einem zweiten Entwurf Reload, Chatwechsel, Abbruch und einen gefüllten Composer prüfen. Bei unklarem Ergebnis den Ziel-Chat vor einem neuen Entwurf prüfen.

Die Abschluss- und Versandprüfung verwenden ChatGPT-DOM-Signale. Die lokale Bestätigung bedeutet, dass ein neuer passender Beitrag im Ziel-Chat sichtbar wurde. Hinweise erscheinen je nach Systemtray auch in der Statusleiste. Die Run-Übersicht zeigt gespeicherte Ergebnisse samt Link zur GitHub-Seite.

Für die verbesserte automatische Analyse auf `fix/automatic-chat-analysis-20261130` wechseln, die Erweiterung in Version 0.2.2 und den ChatGPT-Tab neu laden und den Chat wieder aktivieren. Bei einem verpassten Stop-Signal kann der Worker eine nachweislich neue Antwort über zwei stabile Snapshots bestätigen. Für einen manuellen Test einen konkreten PowerShell-Befehl zur Hardware-Übersicht anfordern und danach „wiederholen“ schreiben. Beide Antworten sollen automatisch zur Befehlsprüfung erscheinen. Bereits verpasste Abschlüsse und alte Analysen lassen sich über **Ausgewählte ChatGPT-Antwort analysieren** nachholen. Zum Rollback auf `fix/active-chat-completion-20261130` wechseln und Erweiterung und GUI neu laden.

Für die Erkennung über die empfangenen Snapshots auf `fix/observed-chat-turns-20261130` wechseln, die GUI neu starten und Bridge 0.2.3 sowie den ChatGPT-Tab neu laden. Einen bestehenden Chat mit mindestens einem sichtbaren Frage-Antwort-Paar aktivieren. Sobald das Brave-Popup **Automatische Analyse – Beobachtung aktiv** anzeigt, eine neue Frage senden. Im Test dient das bisherige Paar als Basis. Für den Rollback zurück auf `fix/automatic-chat-analysis-20261130` wechseln und GUI und Erweiterung neu laden.

### GitHub-Überwachung automatisch starten

Auf `fix/automatic-github-monitoring-20261130` startet die GUI in synchronisierten Chats die lesende Überwachung automatisch, wenn der unmittelbar vorangehende Nutzerbeitrag ausdrücklich darum bittet und Anfrage und Antwort genau einen GitHub-Actions-Run belegen. Beispiel: „Überwache diesen GitHub-Actions-Run und melde mir das Ergebnis“, gefolgt vom Run-Link. Der Worker nimmt den Auftrag bei erkannter Antwort direkt auf. Ein beim ersten Abruf bereits abgeschlossener Run liefert sofort sein API-Ergebnis. Ollama-basierte Vorschläge und unklare Zuordnungen behalten den manuellen Ablauf. Beim Start mit `--manual-github` gelten für neue Aufträge wieder die Freigaben pro Run. Die vorhandene Bridge 0.2.3 kann weiterverwendet werden. Für den Rollback den Worker schließen, auf `fix/observed-chat-turns-20261130` wechseln und den Worker neu starten.

Auf `fix/reliable-worker-actions-20261130` kann die Run-URL auch vor der Aufforderung stehen. Als Test in einem synchronisierten Chat den Run-Link und „bitte um Überwachung des Jobs“ in derselben Nachricht senden. Bei einem bereits beendeten Run zeigt die GUI den gespeicherten Abschluss nach dem ersten erfolgreichen Abruf. Bei privaten Repositories verwendet der Worker `GITHUB_TOKEN`, sofern gesetzt. Antwortet der anonyme Abruf mit HTTP 404, verwendet der Worker die vorhandene Anmeldung der GitHub-CLI (`gh auth status --hostname github.com`). Ein zuvor fehlgeschlagener Abruf kann durch einen neuen ausdrücklichen Auftrag oder erneut über **Run überwachen** gestartet werden.

**Deine Aktion nötig** zeigt die ungelesenen Befehlsprüfungen, Rückfragen und Fortsetzungen. Die Liste bleibt auch nach geschlossenem Chat, abgelaufener Desktop-Meldung und Neustart sichtbar. **Als gelesen markieren** entfernt den Eintrag aus dieser Liste. Ausstehende Alt-Einträge ohne protokollierte Meldung erscheinen nach dem Update.

Auf `fix/windows-action-notification-context-20261130` nennt die Windows-Meldung oben den Ursprungs-Chat und danach die Eingabeart und die konkrete Bitte. Für ein fehlendes Foto zeigt sie beispielsweise **Chat · Hardware-Abnahme**, **Datei oder Foto hochladen** und **Typenschild hochladen**. Der Worker speichert Chat-Titel mit der Aufgabe. Für ältere Einträge ohne verfügbaren Titel zeigt er die Konversations-ID. Die Statusleiste zeigt dieselben Angaben, falls kein Systemtray verfügbar ist. Für das Update oder den Rollback die GUI schließen, den Fix-Branch beziehungsweise `fix/reliable-worker-actions-20261130` auschecken und die GUI wieder starten. Die vorhandene Bridge kann weiterverwendet werden.

### Autoantwort pro Chat

Im gewünschten synchronisierten Chat **Autoantwort für diesen Chat** einschalten. Die Einstellung ist zunächst aus und bleibt pro Konversation gespeichert. Sie gilt für neu abgeschlossene Antworten. **„grün“ senden**, **„rot“ senden** oder **„Weiter“ senden** autorisiert den gerade sichtbaren Vorschlag auch bei ausgeschalteter Checkbox. Brave verschickt ihn beim nächsten Abgleich im selben Chat und bestätigt den Versand erst, wenn der neue Beitrag sichtbar ist.

Die Farben stammen vom überprüften, dem Chat zugeordneten GitHub-Run. Bei ausstehendem, abgebrochenem oder unbekanntem Ergebnis gibt es keine Farbantwort. **Weiter** gilt für eine erkannte Fortsetzung ohne ausstehende Eingabe, Befehlsprüfung oder Freigabe. Der Worker sendet pro Run und Chat sowie pro Fortsetzungsschritt höchstens einmal und erzeugt auf seine Kurzantwort keine weitere Autoantwort. Tabwechsel, Neuladen, ein neuer Beitrag oder ein gefülltes Eingabefeld können einen Versand verhindern. Ausschalten verwirft noch nicht abgeholte Autoantworten.

Ein klar benannter offener Implementierungsschritt auf einem Entwicklungsbranch kann direkt als Fortsetzung erkannt werden. Die Aussage „Es wurde noch nichts produktiv installiert“ beschreibt in diesem Fall den Stand. Bei einer bereits als Benutzereingabe gespeicherten Antwort kann eine erneute Analyse die Fortsetzung anzeigen.

Zum Update die GUI schließen, auf `feature/chat-auto-replies-20261130` wechseln und die GUI neu starten. Unter `brave://extensions` die vorhandene Erweiterung aus `extension-active/` neu laden und die gewünschten Chats wie bisher aktivieren. Die **GPT Active Chat Bridge** zeigt Version **0.2.4**. Zum Rollback die GUI schließen, auf `fix/windows-action-notification-context-20261130` wechseln, die Erweiterung neu laden und die GUI wieder starten.

Auf `fix/ci-auto-reply-delivery-20261130` mit **Bridge 0.2.5** startet auch ein Auftrag wie „Kannst du den Test erneut starten und mich bitten, diesen zu überwachen?“ die Überwachung, wenn die Antwort einen eindeutigen CI-Run belegt. GitHub kann dieselbe Run-ID für mehrere Versuche verwenden. Der Worker wartet bei einem ausdrücklich gewünschten Wiederholungsversuch auf den neuen Versuch. Ist die alte Meldung beim Suchen der Senden-Schaltfläche gescheitert, kann der Vorschlag erneut angeklickt werden, solange er zur aktuellen Antwort gehört. Zum Update die GUI und die Bridge neu laden. Rollback ist der Branch `feature/chat-auto-replies-20261130` mit Bridge 0.2.4.

Für **PR-Checks** auf `fix/ci-pr-classification-20261130` die Worker-GUI neu starten. Sie korrigiert einen aktuellen, fälschlich als Befehlsprüfung gespeicherten PR-CI-Wartehinweis. Neue Beiträge mit PR-Link werden mit **Bridge 0.2.6** als Links übertragen. Dazu die vorhandene Erweiterung unter `brave://extensions` neu laden. Für den Rollback zur Vorgängerversion auf `fix/ci-new-run-delegation-20261130` wechseln und Worker sowie Bridge aus diesem Stand neu laden.

**Bridge 0.2.7** übernimmt PR- und Run-Links auch mit ChatGPTs Verweisparameter. Worker neu starten und die Erweiterung unter `brave://extensions` neu laden. Bei einem bereits erfassten Beitrag den Chat erneut synchronisieren und diese Antwort einmal analysieren. Die Aktion **PR-Checks öffnen** führt zu den Checks des konkreten Pull Requests.

Eine Aufforderung wie „CI für PR #10“ mit „Bitte das Ergebnis mit grün oder rot melden“ erscheint als CI-Auftrag. Fehlt im erfassten Text eine GitHub-Adresse, zeigt der Worker die fehlende Zuordnung an. Beim Start mit dem neuen Worker wird auch eine bereits gespeicherte Fehlklassifikation der aktuellen synchronisierten Antwort korrigiert.

Mit **Bridge 0.2.8** reicht für **PR-Checks öffnen** auch ein Link zur Actions-Übersicht mit einer eindeutigen PR-Nummer im Linktext. Worker neu starten und die Erweiterung unter `brave://extensions` neu laden. Einen bereits erfassten Beitrag erneut synchronisieren und analysieren, damit die Analyse den ergänzten Link verwendet.

**Bridge 0.2.9** übernimmt solche Links auch bei Antworten ohne erkannten Markdown-Container. Nach dem Update den Worker, die Erweiterung und den betreffenden ChatGPT-Tab neu laden. Beim nächsten Sync übernimmt der Worker einen wieder erfassten PR-Link der aktuellen Antwort automatisch.

Mit **Bridge 0.2.10** bleiben Aktivierungen offener Tabs beim Neuladen der Erweiterung gespeichert. Das Popup bietet **Diesen Tab aktivieren** für den aktuellen ChatGPT-Tab. Bei einem bereits aktiven Tab zeigt der Button dessen Zustand. Beim Wechsel der Konversation im Tab endet die Aktivierung für den ursprünglichen Chat. Falls die vorherige Version ihre Sitzung bereits verloren hat, ist eine einmalige Aktivierung beim Umstieg nötig.

Bei aktivierter **Autoantwort für diesen Chat** überwacht der Worker einen aktuellen, ausdrücklich angeforderten CI-Status auch über den PR-Link. Dafür muss die GitHub-CLI Zugriff auf den PR haben. Das Webinterface zeigt Einzelchecks mehrerer Workflows und das Ergebnis für den aktuellen Commit. Sind Checks als erforderlich markiert, bestimmen diese das Ergebnis. Andernfalls zählen alle gemeldeten Checks. Unvollständige Abfragen erzeugen keine Farbmeldung. Der Worker erkennt auch „CI-Workflow überwachen und grün oder rot melden“ ohne Ollama. `--manual-github` schaltet diesen automatischen Pfad aus.

Im Browser lässt sich die Autoantwort pro Chat umschalten. **„grün“ senden**, **„rot“ senden** oder **„Weiter“ senden** stellen genau den sichtbaren Vorschlag für die aktuelle Nachricht in die Warteschlange. Der Versandverlauf zeigt, ob die Bridge den Beitrag im Chat bestätigt hat. Aktuelle Rückfragen und Befehlsprüfungen stehen unter **Deine Aktionen**. Ältere Hinweise und Fortsetzungen lassen sich eingeblendet gemeinsam als gesehen markieren. Zum Start `py -m worker.chat_sync_gui --web` verwenden und **Weboberfläche öffnen** wählen oder `py -m worker.chat_web` starten. Ein Worker-Neustart mit der vorhandenen Bridge genügt.

Ein Abschlussbericht wie „CI bestanden“ mit ausdrücklich offenen Entwicklungsarbeiten wird als **Dann weiter** angezeigt. Beim nächsten Sync kann der Worker einen solchen aktuellen Bericht neu einordnen, wenn dafür bislang nur ein unbestätigter Überwachungsvorschlag gespeichert war.

Zum Update die GUI schließen, `fix/reliable-worker-actions-20261130` auschecken und mit `py -m worker.chat_sync_gui` neu starten. Die Bridge 0.2.3 kann weiterverwendet werden. Für den Rollback die GUI schließen, `fix/automatic-github-monitoring-20261130` auschecken und die GUI neu starten. Die zusätzliche SQLite-Spalte kann bestehen bleiben.

Zum Rollback die GUI schließen, die Erweiterung deaktivieren, auf `feature/gui-readability-polish-20261129` wechseln, `extension-active/` neu laden und die GUI wieder starten. Neue Outbox-Datensätze bleiben in SQLite für diese Version gespeichert. Einen offenen Entwurf bei Bedarf vor dem Wechsel verwerfen.
