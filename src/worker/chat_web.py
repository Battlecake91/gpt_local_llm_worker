"""Loopback workbench for active chats, GitHub runs and approved SSH diagnostics."""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import socket
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from worker.chat_runtime import ChatRuntime, add_worker_options, start_runtime
from worker.chat_outbound import MAX_DRAFT, OutboxError
from worker.approval_state import ApprovalStateError
from worker.chat_sync import create_app
from worker.chat_tasks import identity
from worker.command_review import CommandSource, review, zfs_read_review
from worker.ollama_analysis import command_sources
from worker.github_run_monitor import GitHubMonitorError
from worker.operator_hosts import parse_public_host_key
from worker.ssh_protocol import InvalidSSHRequest, parse_ssh_request
from worker.ssh_chat_diagnostics import ALIASES, diagnostic_commands
from worker.ssh_rehearsal import SSH_BATCH_KIND, TEST_ALIAS, TEST_PROMPT
from worker.ssh_transport import HOST_RE, USER_RE, SSHTransportError
from worker.task_dashboard import ACTION_LABELS, task_view


ASSETS = Path(__file__).with_name("workbench")
LOGGER = logging.getLogger(__name__)


class AnswerSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ChatAction(AnswerSelection):
    kind: Literal["analyse", "watch_ci", "send_reply"]
    url: str | None = Field(default=None, max_length=512)
    text: Literal["grün", "rot", "Weiter"] | None = None


class AutoReplySetting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class AcknowledgeActions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(min_length=1, max_length=100)


class SSHTestAction(AnswerSelection):
    batch_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class DraftAction(AnswerSelection):
    text: str = Field(min_length=1, max_length=MAX_DRAFT)


class DiagnosticAction(AnswerSelection):
    target: Literal["nas", "backup-nas", "vserver"]
    command_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation: str = Field(pattern=r"^[a-f0-9-]{36}$")
    password: SecretStr = Field(default=SecretStr(""), max_length=1024)


async def parse_diagnostic_action(request: Request) -> DiagnosticAction:
    # FastAPI's default validation response includes the original invalid input.
    # This route must never echo back a password, even on malformed requests.
    body = await request.body()
    try:
        if len(body) <= 8192:
            return DiagnosticAction.model_validate_json(body)
    except ValidationError:
        pass
    raise HTTPException(422, "invalid_ssh_confirmation")


def ssh_preview(message, targets, *, rehearsal=None, task_id=None, tab_id=None):
    if not message or not message["complete"] or not SSH_BATCH_KIND.search(message["text"]):
        return None
    try:
        batch = parse_ssh_request(message["text"], set(targets))
        target = targets[batch.host_id]
        if not HOST_RE.fullmatch(target.hostname) or not USER_RE.fullmatch(target.username):
            return {"error": "invalid_target_identity"}
        encoded = target.host_public_key.split()[1]
        digest = hashlib.sha256(base64.b64decode(encoded, validate=True)).digest()
        fingerprint = "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
        parse_public_host_key(target.host_public_key, fingerprint)
    except InvalidSSHRequest as exc:
        return {"error": str(exc)}
    except (ValueError, IndexError):
        return {"error": "invalid_host_key"}

    commands = []
    for command in batch.commands:
        assessment = review(CommandSource(command.command, "shell", 0), None)
        commands.append({"id": command.id, "text": command.command, "timeout": command.timeout_seconds,
                         "risk": assessment.risk, "reason": assessment.risk_reason})
    result = {
        "request_id": batch.request_id, "description": batch.description, "host_id": batch.host_id,
        "hostname": target.hostname, "username": target.username, "port": target.port,
        "fingerprint": fingerprint, "working_directory": batch.working_directory,
        "batch_sha256": batch.command_sha256, "answer_sha256": message["sha256"],
        "commands": commands,
    }
    if rehearsal and batch.host_id == TEST_ALIAS:
        result["test"] = {"supported": rehearsal.supports(batch), **rehearsal.state(task_id, tab_id)}
    return result


def zfs_preview(message):
    if not message or not message["complete"]:
        return None
    commands = {}
    for source in command_sources(message["text"]):
        if assessment := zfs_read_review(source):
            commands.setdefault(assessment.text, {
                "text": assessment.text, "risk": assessment.risk, "reason": assessment.risk_reason,
            })
    return {"advisory": True, "commands": list(commands.values())} if commands else None


def mount_workbench(app, runtime: ChatRuntime, port: int) -> str:
    token = secrets.token_hex(32)
    runtime_store = runtime.store
    outbox = runtime_store.outbox
    ledger = runtime.tasks.ledger

    def authorize(authorization: str | None = Header(default=None)):
        if not authorization or not authorization.isascii() or not hmac.compare_digest(authorization, "Bearer " + token):
            raise HTTPException(401, "session_required")

    auth = [Depends(authorize)]

    def find_chat(tab_id, conversation_id):
        chat = next((row for row in runtime_store.list()
                     if (row["tab_id"], row["conversation_id"]) == (tab_id, conversation_id)), None)
        if chat is None:
            raise HTTPException(404, "chat_not_found")
        return chat

    def selected_answer(tab_id, conversation_id, selection):
        chat = find_chat(tab_id, conversation_id)
        messages = runtime_store.messages(tab_id, conversation_id=conversation_id, online=True)
        answer = messages[-1] if messages else None
        if (chat["generating"] or not answer or not answer["complete"] or answer["role"] != "assistant"
                or (answer["message_id"], answer["sha256"]) != (selection.message_id, selection.sha256)):
            raise HTTPException(409, "answer_changed")
        return answer

    @app.get("/workbench/")
    def workbench_page():
        return FileResponse(ASSETS / "index.html", media_type="text/html")

    @app.get("/workbench/workbench.css")
    def workbench_style():
        return FileResponse(ASSETS / "workbench.css", media_type="text/css")

    @app.get("/workbench/workbench.js")
    def workbench_script():
        return FileResponse(ASSETS / "workbench.js", media_type="text/javascript")

    @app.get("/workbench/api/overview", dependencies=auth)
    def overview():
        chats = runtime_store.list()
        online = {chat["conversation_id"] for chat in chats if chat["online"]}
        actions = [{**row, "label": ACTION_LABELS[row["action"]]} for row in ledger.pending_user_actions()]
        pending = [row for row in actions if row["current"] and row["conversation_id"] in online
                   and row["action"] != "CONTINUE_REQUIRED"]
        pending_ids = {row["task_id"] for row in pending}
        return {
            "chats": [{key: value for key, value in chat.items() if key != "last_seen_seconds"}
                      for chat in chats],
            "pending": pending,
            "archived": [row for row in actions if row["task_id"] not in pending_ids][:100],
            "runs": [{key: run[key] for key in ("url", "status", "conclusion", "name", "active", "error")}
                     for run in runtime.monitor.list()],
            "pull_results": runtime.links.pull_results(),
            "reply_history": outbox.fixed_reply_history(),
            "ssh_targets": sorted(alias for alias in runtime.targets if not runtime.ssh_test or alias != TEST_ALIAS),
            "ssh_test_prompt": TEST_PROMPT if runtime.ssh_test else None,
        }

    @app.get("/workbench/api/chats/{tab_id}/{conversation_id}", dependencies=auth)
    def chat_detail(tab_id: int, conversation_id: str):
        with runtime_store.lock:
            chat = find_chat(tab_id, conversation_id)
            messages = runtime_store.messages(tab_id, conversation_id=conversation_id)
            latest = messages[-1] if messages else None
            answer = next((msg for msg in reversed(messages) if msg["role"] == "assistant"), None)
            task_id = identity(conversation_id, answer) if answer else None
            task = next((row for row in ledger.list({conversation_id}) if row["task_id"] == task_id), None)
            link = runtime.links.status(task_id) if task else None
            current = bool(chat["online"] and not chat["generating"] and answer
                           and answer is latest and answer["complete"])
        pull_result = runtime.links.pull_result(task_id)
        view = task_view(task, link, pull_result=pull_result)
        view["can_approve"] = view["can_approve"] and current
        if chat["generating"]:
            view["headline"] = "ChatGPT antwortet"
            view["next_step"] = "Auf die abgeschlossene Antwort warten."
        elif not chat["online"]:
            view["next_step"] = "Aktiviere den Chat erneut in der Bridge."
        preview = (ssh_preview(answer, runtime.targets, rehearsal=runtime.ssh_test, task_id=task_id, tab_id=tab_id)
                   if current else None)
        if preview is None and not chat["generating"]:
            preview = zfs_preview(answer)
        if preview and preview.get("test"):
            view["headline"] = "SSH-Testauftrag"
            view["next_step"] = ("Das simulierte Ergebnis steht in der SSH-Vorschau."
                                 if preview["test"]["result"] else
                                 "Prüfe die Befehle und starte die Simulation in der SSH-Vorschau.")
        elif preview and (not task or task["action"] in {"NO_ACTION", "REVIEW_COMMAND", ""}):
            if preview.get("advisory"):
                view["headline"] = "ZFS-Befehl zur Prüfung"
                if chat["online"]:
                    view["next_step"] = "Originalbefehl und Risikobewertung stehen in der SSH-Vorschau."
            else:
                view["headline"] = "SSH-Auftrag zur Prüfung" if "error" not in preview else "SSH-Auftrag prüfen"
                view["next_step"] = "Ziel, Befehle und Risikostufen stehen in der SSH-Vorschau."
        suggestion = outbox.suggested_reply(tab_id, conversation_id, answer["message_id"], answer["sha256"]) if current else None
        diagnostics = runtime.diagnostics
        command_options = diagnostic_commands(answer["text"], runtime.targets) if diagnostics and current else {}
        draft = outbox.latest(tab_id, conversation_id, answer["message_id"], answer["sha256"]) if current else None
        return {
            "title": chat["title"], "online": chat["online"], "current": current,
            "view": view, "answer": answer, "messages": messages[-20:], "task": task,
            "ssh": preview,
            "auto_reply": outbox.auto_enabled(conversation_id), "reply_suggestion": suggestion,
            "reply_history": outbox.fixed_reply_history(conversation_id), "pull_result": pull_result,
            "draft_status": draft["status"] if draft else None,
            "diagnostic_commands": list(command_options.values()),
            "diagnostic_targets": [
                {"alias": alias, "destination": f"{host.username}@{host.hostname}:{host.port}" if host else None}
                for alias, host in ((alias, diagnostics.hosts.get(alias)) for alias in ALIASES)
            ] if command_options else [],
        }

    @app.post("/workbench/api/chats/{tab_id}/{conversation_id}/draft", dependencies=auth)
    def create_draft(tab_id: int, conversation_id: str, action: DraftAction):
        with runtime_store.lock:
            selected_answer(tab_id, conversation_id, action)
            try:
                if runtime.bridge_token in action.text or token in action.text:
                    raise OutboxError("possible_secret")
                outbox.create(tab_id, conversation_id, action.message_id, action.sha256, action.text)
            except OutboxError as exc:
                raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/workbench/api/chats/{tab_id}/{conversation_id}/ssh-diagnostic", dependencies=auth)
    def run_diagnostic(tab_id: int, conversation_id: str,
                       action: Annotated[DiagnosticAction, Depends(parse_diagnostic_action)]):
        diagnostics = runtime.diagnostics
        if not diagnostics or action.target not in diagnostics.hosts:
            raise HTTPException(404, "ssh_target_unavailable")
        with runtime_store.lock:
            answer = selected_answer(tab_id, conversation_id, action)
            proposal = diagnostic_commands(answer["text"], runtime.targets).get(action.command_id)
            if not proposal:
                raise HTTPException(409, "ssh_command_changed")
            try:
                diagnostics.reserve(action.confirmation)
            except SSHTransportError as exc:
                raise HTTPException(409, str(exc)) from exc
        try:
            text = diagnostics.execute(action.target, proposal, action.password.get_secret_value())
        except (SSHTransportError, OSError):
            raise HTTPException(409, "ssh_diagnostic_failed") from None
        with runtime_store.lock:
            selected_answer(tab_id, conversation_id, action)
        return {"text": text}

    @app.post("/workbench/api/chats/{tab_id}/{conversation_id}/auto-reply", dependencies=auth)
    def set_auto_reply(tab_id: int, conversation_id: str, setting: AutoReplySetting):
        with runtime_store.lock:
            find_chat(tab_id, conversation_id)
            outbox.set_auto(conversation_id, setting.enabled)
        return {"ok": True}

    @app.post("/workbench/api/chats/{tab_id}/{conversation_id}/action", dependencies=auth)
    def chat_action(tab_id: int, conversation_id: str, action: ChatAction):
        with runtime_store.lock:
            answer = selected_answer(tab_id, conversation_id, action)
            if action.kind == "analyse":
                if not runtime.tasks.enqueue(tab_id, manual=True, conversation_id=conversation_id,
                                             message_key=(action.message_id, action.sha256)):
                    raise HTTPException(409, "analysis_already_running")
            elif action.kind == "send_reply":
                if action.text is None:
                    raise HTTPException(422, "displayed_reply_required")
                try:
                    outbox.send_suggestion(tab_id, conversation_id, action.message_id, action.sha256, action.text)
                except OutboxError as exc:
                    raise HTTPException(409, str(exc)) from exc
            else:
                if action.url is None:
                    raise HTTPException(422, "displayed_run_url_required")
                try:
                    runtime.links.approve(identity(conversation_id, answer), expected_url=action.url, tab_id=tab_id)
                except GitHubMonitorError as exc:
                    raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/workbench/api/chats/{tab_id}/{conversation_id}/ssh-test", dependencies=auth)
    def simulate_ssh(tab_id: int, conversation_id: str, action: SSHTestAction):
        if not runtime.ssh_test:
            raise HTTPException(404, "ssh_test_not_enabled")
        with runtime_store.lock:
            answer = selected_answer(tab_id, conversation_id, action)
            task_id = identity(conversation_id, answer)
            try:
                result = runtime.ssh_test.simulate(task_id, tab_id, conversation_id,
                                                   answer["text"], action.batch_sha256)
            except (ApprovalStateError, InvalidSSHRequest) as exc:
                raise HTTPException(409, str(exc)) from exc
            ledger.acknowledge_user_action(task_id)
            return result

    @app.post("/workbench/api/pending/{task_id}/ack", dependencies=auth)
    def acknowledge(task_id: str):
        ledger.acknowledge_user_action(task_id)
        return {"ok": True}

    @app.post("/workbench/api/pending/ack", dependencies=auth)
    def acknowledge_many(body: AcknowledgeActions):
        pending_ids = {row["task_id"] for row in ledger.pending_user_actions()}
        ledger.acknowledge_user_actions([key for key in set(body.task_ids) if key in pending_ids])
        return {"ok": True}

    return f"http://127.0.0.1:{port}/workbench/#{token}"


def create_web_app(runtime: ChatRuntime, port: int):
    app = create_app(runtime.store, runtime.bridge_token, runtime.extension_id, workbench_port=port)
    url = mount_workbench(app, runtime, port)

    async def tick(stop):
        while not stop.is_set():
            try:
                await asyncio.to_thread(runtime.tick)
            except sqlite3.OperationalError:
                LOGGER.warning("Die lokale Chat-Datenbank ist vorübergehend nicht verfügbar.")
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass

    @asynccontextmanager
    async def lifespan(_app):
        stop = asyncio.Event()
        polling = asyncio.create_task(tick(stop))
        try:
            yield
        finally:
            stop.set()
            try:
                await polling
            finally:
                await asyncio.to_thread(runtime.close)

    app.router.lifespan_context = lifespan
    return app, url


def main():
    parser = argparse.ArgumentParser(description="Lokale Weboberfläche für den Chat-Worker")
    add_worker_options(parser)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port muss zwischen 1 und 65535 liegen")
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", args.port))
            listener.listen()
        except OSError as exc:
            parser.error(f"Loopback-Port {args.port} ist nicht verfügbar: {exc}")
        runtime = start_runtime(args, parser)
        app, url = create_web_app(runtime, args.port)
        print("Weboberfläche: " + url, flush=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
        uvicorn.Server(config).run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
