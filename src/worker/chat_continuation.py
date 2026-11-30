"""Source checks shared by checkpoint classification and fixed reply preparation."""
from __future__ import annotations

import re

from worker.ollama_analysis import command_sources


CONTINUATION_BLOCK = re.compile(
    r"\b(?:freigabe\w*|genehmig\w*|bestätig\w*|passw\w*|approv\w*|confirm\w*|permission\w*|"
    r"wähle|entscheide|beantworte|lade\s+[^\n.!?]{1,120}\s+hoch|upload)\b", re.IGNORECASE)

OPEN_IMPLEMENTATION = re.compile(
    r"^[ \t]*(?:Offen ist noch|Offen bleibt(?: noch)?) "
    r"(?P<step>die (?:Anpassung|Korrektur|Erweiterung|Ergänzung|Implementierung|Integration|Umsetzung)"
    r" (?:des|der|von) [^.?!\r\n]{1,220})(?=[.!?\r\n]|$)",
    re.IGNORECASE | re.MULTILINE,
)
DEVELOPMENT_CONTEXT = re.compile(
    r"\b(?:Entwicklungsbranch|Entwicklungszweig|Regressionstest)\w*\b", re.IGNORECASE)
CHECKPOINT_BLOCK = re.compile(
    r"\?|\b(?:bitte|sobald|bevor|entscheidung\w*|zunächst benötig\w*|warte\w* auf|fehlende zugangsdaten|"
    r"du (?:musst|sollst|kannst)|dein(?:e[nrms]?)? (?:teil|aufgabe|test|server|rechner|nas)|"
    r"installiere\w*|teste|führe|kopiere|starte|öffne|füge|deploy\w*|rollout\w*|neustart\w*|"
    r"manuell(?:e[nrms]?)? (?:prüfung|eingabe|anpassung|konfiguration)|"
    r"(?:ci|checks|pipeline|workflow) (?:läuft|laufen|steht aus))\b",
    re.IGNORECASE,
)
TECHNICAL_CONFIRMATION = re.compile(
    r"\bvor der abschließenden Bestätigung der [\w-]*generation\b", re.IGNORECASE)
INLINE_REFERENCE = re.compile(
    r"(?:[A-Z][A-Za-z0-9_]*(?:\.[A-Z][A-Za-z0-9_]*)+|"
    r"(?:fix|feature)/[A-Za-z0-9][A-Za-z0-9_-]*)")
USER_HOLD = re.compile(
    r"\b(?:nicht (?:weitermachen|fortfahren)|warte auf mein\w*|"
    r"erst nach mein\w* (?:freigabe|bestätigung|entscheidung))\b", re.IGNORECASE)


def implementation_checkpoint(answer: str, preceding_request: str) -> str | None:
    """Return a stated coding step for a narrow, unblocked development checkpoint."""
    match = OPEN_IMPLEMENTATION.search(answer)
    if (not match or not DEVELOPMENT_CONTEXT.search(answer)
            or CHECKPOINT_BLOCK.search(answer) or USER_HOLD.search(preceding_request)):
        return None
    if CONTINUATION_BLOCK.search(TECHNICAL_CONFIRMATION.sub("", answer)):
        return None
    if any(not (source.in_prose and INLINE_REFERENCE.fullmatch(source.text))
           for source in command_sources(answer)):
        return None
    return match["step"].split(",", 1)[0].strip()
