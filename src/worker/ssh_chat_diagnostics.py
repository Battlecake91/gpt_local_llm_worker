"""Manually confirmed, source-bound diagnostic commands for the workbench."""
from __future__ import annotations

import hashlib
import re
import threading

from worker.command_review import SSH_DIAGNOSTIC, ZFS_READ
from worker.ollama_analysis import command_sources
from worker.ssh_protocol import InvalidSSHRequest, parse_ssh_request
from worker.ssh_rehearsal import SSH_BATCH_KIND, TEST_ALIAS
from worker.ssh_transport import OpenSSHRunner, SSHHostConfig, SSHTransportError, pinned_host_file, ssh_argv


ALIASES = ("nas", "backup-nas", "vserver")
SIMPLE_READS = {"uptime", "free -h", "df -h"}
SUDO = re.compile(r"sudo[ \t]+(?:-k[ \t]+)?(?:--[ \t]+)?")


def diagnostic_commands(text, targets):
    if SSH_BATCH_KIND.search(text):
        try:
            batch = parse_ssh_request(text, set(targets) | set(ALIASES) | {TEST_ALIAS})
        except InvalidSSHRequest:
            return {}
        if batch.host_id == TEST_ALIAS:
            return {}
        sources = (item.command for item in batch.commands)
    else:
        sources = (source.text for source in command_sources(text))
    proposals = {}
    for source in sources:
        inner = source.strip()
        if len(inner) > 1024 or "\n" in inner or "\r" in inner:
            continue
        if wrapper := SSH_DIAGNOSTIC.fullmatch(inner):
            inner = wrapper["command"]
        sudo = SUDO.match(inner)
        command = inner[sudo.end():] if sudo else inner
        if not (command in SIMPLE_READS or ZFS_READ.fullmatch(command)):
            continue
        digest = hashlib.sha256(source.encode()).hexdigest()
        proposals[digest] = {"id": digest, "source": source, "command": command, "sudo": bool(sudo),
                             "execution": "sudo -k -S -p '' -- " + command if sudo else command}
    return proposals


class ChatDiagnostics:
    def __init__(self, hosts: dict[str, SSHHostConfig], runner=None):
        self.hosts = hosts
        self.runner = runner if runner is not None else OpenSSHRunner()
        self.lock = threading.Lock()
        self.claimed = set()

    def reserve(self, key):
        with self.lock:
            if key in self.claimed:
                raise SSHTransportError("ssh_already_confirmed")
            self.claimed.add(key)

    def execute(self, target, proposal, password):
        config = self.hosts[target]
        data = None
        if proposal["sudo"]:
            if not password or any(ch in password for ch in "\r\n\x00") or len(password.encode()) > 1024:
                raise SSHTransportError("sudo_password_required")
            data = password.encode() + b"\n"
        with pinned_host_file(config) as path:
            argv = ssh_argv(config, path, "/", proposal["execution"])
            result = self.runner.run(argv, 30, 6200, stdin_data=data)
        heading = f"SSH {target} · {'sudo ' if proposal['sudo'] else ''}{proposal['command']}"
        status = "Zeitlimit erreicht" if result.timed_out else f"Exitcode {result.exit_code}"
        if result.truncated:
            status += " · Ausgabe gekürzt"
        output = "\n".join(part for part in (result.stdout, result.stderr) if part)
        output = "".join(ch for ch in output.replace("\r\n", "\n") if ch in "\n\t" or ord(ch) >= 32)
        draft = f"{heading}\n{status}\n\n{output}".strip()
        if password:
            draft = draft.replace(password, "[entfernt]")
        if len(draft) > 7500:
            draft = draft[:7500] + "\n[Ausgabe für den Entwurf gekürzt]"
        return draft
