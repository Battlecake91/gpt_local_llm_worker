"""Workbench rehearsal using the offline mock ledger and static fixtures."""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import replace
from pathlib import Path

from worker.approval_state import ApprovalStateError, ApprovalStore
from worker.live_approval import LiveTargetBinding
from worker.mock_executor import FixtureReply, MockHost, MockSSHExecutor
from worker.ssh_protocol import SSHBatchRequest, parse_ssh_request

SSH_BATCH_KIND = re.compile(r'"kind"\s*:\s*"ssh_batch"')
TEST_ALIAS = "ssh-test"
TEST_TARGET_FIELD = re.compile(r'"target"\s*:\s*"ssh-test"')
TEST_KEY_BYTES = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
TEST_TARGET = LiveTargetBinding(
    TEST_ALIAS, "ssh-test.example.invalid", 22, "testoperator",
    "ssh-ed25519 " + base64.b64encode(TEST_KEY_BYTES).decode("ascii"),
)
TEST_PIN = "SHA256:" + base64.b64encode(hashlib.sha256(TEST_KEY_BYTES).digest()).decode("ascii").rstrip("=")
FIXTURES = {
    "uptime": FixtureReply(stdout=" 10:00:00 up 2 days,  1 user,  load average: 0.08, 0.07, 0.05\n"),
    "df -h": FixtureReply(stdout="Filesystem      Size  Used Avail Use% Mounted on\n"
                                 "/dev/mock        40G   12G   28G  30% /\n"),
    "free -h": FixtureReply(stdout="               total        used        free      available\n"
                                   "Mem:           4.0Gi       1.0Gi       3.0Gi          3.0Gi\n"),
    "zfs list": FixtureReply(stdout="NAME         USED  AVAIL  REFER  MOUNTPOINT\n"
                                    "mock/data   12.0G  28.0G  12.0G  /mock/data\n"),
}
TEST_PROMPT = (
    "Gib mir für den lokalen SSH-Prüfmodus genau einen JSON-Codeblock mit einem "
    "strukturierten Auftrag. Verwende schema_version: 1, kind: ssh_batch, "
    "request_id: probe-1, target: ssh-test, working_directory: /tmp und eine kurze "
    "description. Verwende in commands die Befehle uptime, df -h, free -h und zfs list. "
    "Jeder Eintrag braucht eine eindeutige id, command und timeout_seconds: 5. "
    "Die Befehle sind für eine Simulation bestimmt."
)


def is_test_batch(text: str) -> bool:
    return bool(SSH_BATCH_KIND.search(text) and TEST_TARGET_FIELD.search(text))


class SSHRehearsal:
    def __init__(self, path: Path):
        self.store = ApprovalStore(path)
        self.store.recover_unknown()
        self.executor = MockSSHExecutor(self.store, {
            TEST_ALIAS: MockHost(TEST_ALIAS, TEST_TARGET.username, TEST_PIN),
        })

    @staticmethod
    def supports(batch: SSHBatchRequest) -> bool:
        return batch.host_id == TEST_ALIAS and all(command.command in FIXTURES for command in batch.commands)

    def state(self, task_id: str, tab_id: int) -> dict:
        request_id = f"probe-{tab_id}-{task_id}"
        record = self.store.get(request_id)
        return {"status": record["status"] if record else None, "result": self.store.get_mock_result(request_id)}

    def simulate(self, task_id: str, tab_id: int, conversation_id: str, text: str,
                 displayed_digest: str) -> dict:
        batch = parse_ssh_request(text, {TEST_ALIAS})
        if not self.supports(batch) or batch.command_sha256 != displayed_digest:
            raise ApprovalStateError("test_batch_not_confirmed")
        # A model-chosen request ID can recur in other answers. Only the exact
        # tab, conversation and message digest determine the local rehearsal ID.
        batch = replace(batch, request_id=f"probe-{tab_id}-{task_id}")
        self.store.propose(batch, tab_id=tab_id, conversation_id=conversation_id)
        record = self.store.get(batch.request_id)
        if result := self.store.get_mock_result(batch.request_id):
            return result
        if record["status"] == "PROPOSED":
            approval = self.store.approve(batch.request_id, command_sha256=displayed_digest,
                                          authenticated_operator="local-workbench-rehearsal")
        elif record["status"] == "APPROVED":
            approval = record["approval_id"]
        else:
            raise ApprovalStateError("test_batch_already_claimed")
        fixtures = {command.id: FIXTURES[command.command] for command in batch.commands}
        return self.executor.execute(batch.request_id, approval, command_sha256=displayed_digest, fixtures=fixtures)
