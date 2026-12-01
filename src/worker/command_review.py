"""Source-bound advisory command review. No execution or approval interface."""
from __future__ import annotations

import re
from dataclasses import dataclass

from worker.ollama_analysis import CommandSource, named_hosts


@dataclass(frozen=True)
class CommandReview:
    text: str
    shell: str
    risk: str
    risk_reason: str


PRIVILEGED = re.compile(
    r"\b(?:sudo|runas|doas|su|rm|format|mkfs(?:\.\w+)?|wipefs|diskpart|shutdown|reboot|"
    r"Remove-Item|Clear-Disk|Format-Volume|Invoke-Expression)\b|\b(?:zpool|zfs)\s+destroy\b",
    re.IGNORECASE,
)
CHANGE = re.compile(
    r"(?:systemctl (?:start|stop|restart|enable|disable)|zfs snapshot|"
    r"Set-Service|Start-Service|Stop-Service) [A-Za-z0-9_./@-]+", re.IGNORECASE
)
READ_SHELL = re.compile(
    r"(?:uptime|free(?: -[hm])?|df(?: -h)?|(?:systemctl status|zpool status)"
    r"(?: [A-Za-z0-9_.@-]+)?)"
)
READ_POWERSHELL = re.compile(
    r"Get-Service(?: \| Where-Object Status -eq (?:Running|Stopped))?|"
    r"Get-(?:Process|Date|Host)|Get-CimInstance Win32_OperatingSystem"
    r"(?: \| Select-Object [A-Za-z]+(?:, [A-Za-z]+)*)?", re.IGNORECASE
)
SSH = re.compile(r"(?im)^\s*ssh(?:\.exe)?\b[^\r\n]*")
SIMPLE_SSH = re.compile(
    r"\s*ssh(?:\.exe)?[ \t]+(?:-t[ \t]+)?(?:-p[ \t]+[0-9]{1,5}[ \t]+)?"
    r"(?:[\w.-]+@)?([a-z0-9][\w.-]*)(?:[ \t].*)?", re.IGNORECASE
)
ZFS_READ = re.compile(
    r"(?:zfs[ \t]+list(?:[ \t]+(?:-[Hpr]+|-[osS][ \t]+[a-z][a-z0-9_,]*|"
    r"-t[ \t]+(?:all|(?:filesystem|volume|snapshot|bookmark)(?:,(?:filesystem|volume|snapshot|bookmark))*)))*"
    r"|zpool[ \t]+status(?:[ \t]+-[vxPLg]+)*)"
    r"(?:[ \t]+[A-Za-z0-9_][A-Za-z0-9_./:@-]*)*"
)
SSH_DIAGNOSTIC = re.compile(
    r"ssh(?:\.exe)?[ \t]+(?:-t[ \t]+)?(?:-p[ \t]+[0-9]{1,5}[ \t]+)?"
    r"(?:[\w.-]+@)?[a-zA-Z0-9][\w.-]*[ \t]+(?P<quote>['\"])(?P<command>[^'\"]+)(?P=quote)"
)
ELEVATION = re.compile(r"(?:sudo|doas)[ \t]+")


def zfs_read_review(source: CommandSource) -> CommandReview | None:
    elevated = False
    remote = False
    lines = source.text.strip().splitlines()
    for line in lines:
        command = line.strip()
        if wrapper := SSH_DIAGNOSTIC.fullmatch(command):
            command = wrapper["command"]
            remote = True
        if prefix := ELEVATION.match(command):
            elevated = True
            command = command[prefix.end():]
        if not ZFS_READ.fullmatch(command):
            return None
    if not lines:
        return None
    shell = "ssh" if remote else "shell" if source.shell == "unknown" else source.shell
    if elevated:
        return CommandReview(source.text, shell, "MEDIUM", "Lesende ZFS-Abfrage mit angeforderten erhöhten Rechten.")
    return CommandReview(source.text, shell, "LOW", "Bekannte lesende ZFS-Abfrage.")


def target_for(sources: tuple[CommandSource, ...], answer: str, paired_prompt: str,
               allowed_hosts: set[str]) -> str | None:
    if not sources:
        return None
    mentions = named_hosts(answer[:sources[0].offset], allowed_hosts)
    mentions |= named_hosts(paired_prompt, allowed_hosts)
    known = {alias.casefold(): alias for alias in allowed_hosts}
    for source in sources:
        for match in SSH.finditer(source.text):
            destination = SIMPLE_SSH.fullmatch(match[0])
            alias = known.get(destination[1].casefold()) if destination else None
            if alias is None:
                return None
            mentions.add(alias)
    return next(iter(mentions)) if len(mentions) == 1 else None


def review(source: CommandSource, model_risk: str | None) -> CommandReview:
    if assessment := zfs_read_review(source):
        return assessment
    lines = [line.strip(" ") for line in source.text.split("\n") if line.strip()]
    shell = "ssh" if SSH.match(source.text) else source.shell
    if shell == "unknown" and lines:
        if all(READ_POWERSHELL.fullmatch(line) or re.match(r"^[A-Z][a-z]+-[A-Z]\w*\b", line) for line in lines):
            shell = "powershell"
        elif all(READ_SHELL.fullmatch(line) for line in lines):
            shell = "shell"
    read = READ_POWERSHELL if shell == "powershell" else READ_SHELL
    if PRIVILEGED.search(source.text) or model_risk == "HIGH":
        risk, reason = "HIGH", "Privilegierter oder potenziell destruktiver Befehl erkannt." if (
            PRIVILEGED.search(source.text)) else "Ollama meldet hohes Risiko."
    elif (lines and all(read.fullmatch(line) for line in lines)
          and shell in {"powershell", "bash", "sh", "shell", "zsh", "fish"}):
        risk, reason = "LOW", "Alle Zeilen entsprechen bekannten lesenden Befehlsformen."
        if model_risk in {"MEDIUM", "UNKNOWN"}:
            risk, reason = model_risk, "Ollama meldet mögliche oder ungeklärte Seiteneffekte."
    elif (any(CHANGE.fullmatch(line) for line in lines) and
          all(read.fullmatch(line) or CHANGE.fullmatch(line) for line in lines)):
        risk, reason = "MEDIUM", "Mindestens eine Zeile kann den Systemzustand ändern."
    else:
        risk, reason = "UNKNOWN", "Befehl oder Zusammensetzung nicht zuverlässig bewertbar."
    return CommandReview(source.text, shell, risk, reason)
