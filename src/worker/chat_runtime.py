"""Shared configuration for the desktop and browser entry points."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from worker.chat_gui_pairing import PairingConfigError, default_config_dir, load_pairing
from worker.chat_sync import ChatStore
from worker.chat_task_classifier import ChatTaskClassifier
from worker.chat_tasks import ChatTaskEngine, identity
from worker.github_run_monitor import GitHubRunMonitor
from worker.github_task_links import TaskRunLinks
from worker.live_approval import LiveTargetBinding
from worker.operator_review_gui import load_local_targets
from worker.operator_ssh_import import inspect_alias
from worker.ssh_chat_diagnostics import ALIASES, ChatDiagnostics
from worker.ssh_rehearsal import SSHRehearsal, TEST_ALIAS, TEST_TARGET
from worker.ssh_transport import SSHHostConfig


def add_worker_options(parser):
    directory = default_config_dir()
    data_directory = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "gpt-local-llm-worker"
    parser.add_argument("--extension-id", help="Required for initial Bridge pairing")
    parser.add_argument("--reset-bridge-token", action="store_true")
    parser.add_argument("--bridge-config", type=Path, default=directory / "bridge-credentials.json")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--db", type=Path, default=data_directory / "active-chats.sqlite3")
    parser.add_argument("--ollama-profiles", type=Path, default=data_directory / "ollama-profiles.json")
    parser.add_argument("--targets", type=Path, help="Local SSH allowlist for advisory review")
    parser.add_argument("--ssh-test", action="store_true", help="Enable offline SSH rehearsal in the workbench")
    parser.add_argument("--ssh-live-target", action="append", nargs=3, default=[],
                        metavar=("ALIAS", "FINGERPRINT", "IDENTITY"),
                        help="Enable manually approved read-only SSH for a verified OpenSSH alias")
    parser.add_argument("--manual-github", action="store_true", help="Require per-run approval")


@dataclass
class ChatRuntime:
    store: ChatStore
    tasks: ChatTaskEngine
    monitor: GitHubRunMonitor
    links: TaskRunLinks
    extension_id: str
    bridge_token: str
    targets: dict[str, LiveTargetBinding]
    ssh_test: SSHRehearsal | None = None
    diagnostics: ChatDiagnostics | None = None

    def tick(self):
        self.tasks.tick()
        chats = [chat for chat in self.store.list() if chat["online"] and not chat["generating"]]
        conversations = {chat["conversation_id"] for chat in chats}
        tasks = {row["task_id"]: row for row in self.tasks.ledger.list(conversations)
                 if row["status"] == "DONE" and row["action"] == "WAIT_GITHUB_ACTIONS"}
        if not tasks:
            return
        for chat in chats:
            cid, tab = chat["conversation_id"], chat["tab_id"]
            messages = self.store.messages(tab, conversation_id=cid, online=True)
            if not messages or messages[-1]["role"] != "assistant" or not messages[-1]["complete"]:
                continue
            task_id = identity(cid, messages[-1])
            task = tasks.get(task_id)
            if task:
                self.links.propose(task, chat, messages)

    def close(self):
        self.tasks.shutdown()
        self.monitor.shutdown()


def start_runtime(args, parser) -> ChatRuntime:
    try:
        extension_id, bridge_token = load_pairing(args.bridge_config, args.extension_id,
                                                  reset_token=args.reset_bridge_token)
    except (PairingConfigError, OSError) as exc:
        parser.error("Bridge-Konfiguration: " + str(exc))
    try:
        targets = load_local_targets(args.targets) if args.targets else {}
        live_hosts = {}
        for alias, fingerprint, identity_file in args.ssh_live_target:
            if alias not in ALIASES or alias in live_hosts:
                raise ValueError(f"Unzulässiger oder mehrfach konfigurierter Alias {alias}")
            target = inspect_alias(alias, fingerprint)
            if target.hostname.casefold().rstrip(".").endswith(".invalid"):
                raise ValueError(f"Synthetisches Ziel {alias}")
            live_hosts[alias] = SSHHostConfig(alias, target.hostname, target.username, target.port,
                                              Path(identity_file).expanduser(), target.host_public_key)
            targets[alias] = target
    except (ValueError, OSError) as exc:
        parser.error("SSH-Zielliste: " + str(exc))
    store = ChatStore(args.db)
    ssh_test = None
    if args.ssh_test:
        if TEST_ALIAS in targets:
            parser.error(f"--ssh-test reserviert den Zielalias {TEST_ALIAS}")
        targets[TEST_ALIAS] = TEST_TARGET
        ssh_test = SSHRehearsal(args.db.with_name(args.db.name + ".ssh-test.sqlite3"))
    classifier = ChatTaskClassifier(args.ollama_profiles, allowed_hosts=set(targets), ssh_test=ssh_test is not None)
    monitor = GitHubRunMonitor(store)
    links = TaskRunLinks(store, monitor)
    tasks = ChatTaskEngine(store, classifier,
                           direct_task=None if args.manual_github else links.enroll_requested,
                           direct_recovery=None if args.manual_github else links.recover_current)
    if not args.manual_github:
        monitor.poll_chat_ci = links.poll_chat_ci
    return ChatRuntime(store, tasks, monitor, links, extension_id, bridge_token, targets, ssh_test,
                       ChatDiagnostics(live_hosts) if live_hosts else None)
