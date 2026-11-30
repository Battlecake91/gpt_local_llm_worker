# Entwicklung und Abnahme

Ein Meilenstein liefert einen vollständigen Arbeitsablauf mit überprüfbarem Ergebnis. Bevor er zur Abnahme geht, werden die beteiligten Komponenten gemeinsam getestet. Code-Teilschritte können auf demselben Branch zusammenlaufen. Für die Abnahme zählt das Ergebnis des gesamten Ablaufs in der CI.

| Meilenstein | Abnahmekriterium |
| --- | --- |
| Meldungen erkennen, CI prüfen und im Chat antworten | Chromium lädt die Active Chat Bridge, verbindet den Test-Chat mit der Worker-API und erfasst eine neu abgeschlossene Assistentenantwort. Die CI-Prüfung erreicht den aktuellen Versuch, auch bei einer Folgefrage oder „wiederholen“ zum selben Run. Die Abnahme prüft die sichtbare Kurzantwort auch nach der Wiederaufnahme eines bereits erfassten, offenen Vorschlags. Fortsetzung, Ein-Klick-Versand, Rückfragen und mehrzeilige Befehle werden gemeinsam mit diesem Ablauf geprüft. |
| Wiederanlauf und Fehlerdiagnose | Reload, Chatwechsel, Abbruch und temporäre Ausfälle werden im integrierten Test durchgespielt. Die GUI zeigt den Grund für einen unterbliebenen Versand. Ein Wiederanlauf sendet keine bereits bestätigte Antwort erneut. |
| Freigabe für die reale Umgebung | Ein Abnahmelauf in einem dafür freigegebenen Brave-Testchat bestätigt die aktuelle ChatGPT-Oberfläche, die Windows-Meldung und die sichtbare Zustellung. Danach bilden die automatisierten Tests die laufende Regression für den freigegebenen Stand. |

## Automatisierte Abnahme

Pushes auf `feature/**` und `fix/**` sowie Pull Requests starten die bestehenden Regressionen und den Chromium-Abnahmetest unter Windows und Linux. Der Abnahmetest verwendet die reale Manifest-V3-Erweiterung und eine echte Worker-API auf einem freien Loopback-Port. Seine temporäre Erweiterungskopie ersetzt ausschließlich die Loopback-Portnummer. Der Chat läuft in einem separaten Browserprofil mit synthetischer HTML-Seite. GitHub und Ollama werden durch kontrollierte HTTP-Antworten abgebildet. Ein Versandtest erfordert den beobachteten Browserbeitrag und den passenden gespeicherten Zustellbeleg. [Playwright-Dokumentation zu Erweiterungen](https://playwright.dev/python/docs/chrome-extensions)

### Lokal

Die Abnahme benötigt Python ab 3.11 und das mit Playwright gelieferte Chromium. Für die einmalige Einrichtung gelten diese Befehle.

```powershell
python -m pip install -e '.[test,acceptance]'
python -m playwright install --no-shell chromium
```

Auf Linux bei fehlenden Systembibliotheken für die Chromium-Installation zusätzlich `--with-deps` verwenden. Anschließend genügt ein Befehl pro Abnahmelauf.

```powershell
python -m pytest -q tests/acceptance
```

Für die schnelle Python-Regression ohne Browserinstallation dient `python -m pytest -q -m "not acceptance"`. Die JavaScript-Fixtures laufen mit `node --test tests/*.cjs`.
