"use strict";

const byId = (id) => document.getElementById(id);
const sessionKey = "gpt-local-worker.workbench";
const suppliedToken = location.hash.slice(1);
if (/^[a-f0-9]{64}$/.test(suppliedToken)) {
  sessionStorage.setItem(sessionKey, suppliedToken);
  history.replaceState(null, "", location.pathname);
}
const token = sessionStorage.getItem(sessionKey);
const connection = byId("connection");
const feedback = byId("feedback");
let selection = null;
let chatsKey = "";
let pendingKey = "";
let runsKey = "";
let activityKey = "";
let detailKey = "";
let refreshing = false;
let refreshAgain = false;
let sessionRequired = false;
let draftContext = null;
let diagnosticKey = "";

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function report(message) {
  feedback.textContent = message;
  feedback.hidden = !message;
}

async function request(path, body) {
  const headers = {Authorization: "Bearer " + token};
  const options = {headers, cache: "no-store"};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const response = await fetch("api/" + path, options);
  if (response.status === 401) {
    sessionRequired = true;
    sessionStorage.removeItem(sessionKey);
    throw new Error("Öffne den aktuellen Startlink des Workers.");
  }
  if ([404, 409].includes(response.status)) {
    const detail = (await response.json()).detail;
    const explanation = {
      chat_not_found: "Der Chat ist nicht mehr in der Bridge verfügbar.",
      existing_draft: "Für diesen Chat wartet schon ein Entwurf im Bridge-Popup.",
      origin_unavailable: "Aktiviere und synchronisiere den Ziel-Chat in der Bridge.",
      possible_secret: "Prüfe die Nachricht auf Zugangsdaten.",
      invalid_draft_text: "Prüfe Länge und Inhalt der Nachricht.",
      ssh_diagnostic_failed: "Die SSH-Diagnose konnte nicht gestartet werden. Prüfe Ziel und Sudo-Passwort.",
      ssh_already_confirmed: "Diese Freigabe wurde bereits verarbeitet.",
      ssh_target_unavailable: "Dieses SSH-Ziel ist nicht eingerichtet.",
    }[detail];
    throw new Error(explanation || "Die Aufgabe hat sich geändert. Prüfe den aktuellen Stand.");
  }
  if (!response.ok) throw new Error("Die Anfrage konnte nicht abgeschlossen werden.");
  return response.json();
}

function button(label, handler, primary = false) {
  const element = node("button", label, primary ? "primary" : "");
  element.type = "button";
  element.addEventListener("click", () => handler(element));
  return element;
}

function actionButton(label, endpoint, body, primary = false) {
  return button(label, async (element) => {
    element.disabled = true;
    try {
      await request(endpoint, body);
      report("Aktion übernommen.");
    } catch (error) {
      report(error.message);
    } finally {
      element.disabled = false;
      refresh();
    }
  }, primary);
}

function link(url, label) {
  const github = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/(?:actions\/runs\/[0-9]+|pull\/[0-9]+\/checks)$/;
  if (!github.test(url || "")) return null;
  const element = node("a", label);
  element.href = url;
  element.target = "_blank";
  element.rel = "noopener noreferrer";
  return element;
}

function select(page, chat = null) {
  if (selection?.conversation_id !== chat?.conversation_id || selection?.tab_id !== chat?.tab_id) {
    byId("chat-draft").value = "";
    byId("ssh-draft-result").hidden = true;
    byId("ssh-draft-result").replaceChildren();
  }
  selection = chat;
  draftContext = null;
  diagnosticKey = "";
  byId("submit-chat-draft").disabled = true;
  byId("chat-diagnostic").hidden = true;
  detailKey = "";
  report("");
  byId("overview").hidden = page !== "overview";
  byId("ssh").hidden = page !== "ssh";
  byId("chat-detail").hidden = page !== "chat";
  if (page === "chat") {
    byId("chat-title").textContent = chat.title || "Unbenannter Chat";
    byId("task").replaceChildren(node("p", "Chat wird geladen …", "muted"));
    byId("history").open = false;
    byId("turns").replaceChildren();
    byId("chat-ssh").hidden = true;
  }
  for (const element of document.querySelectorAll("aside button")) element.removeAttribute("aria-current");
  const selected = page === "chat" ? byId("chat-" + chat.tab_id) : byId("open-" + page);
  selected?.setAttribute("aria-current", "page");
  refresh();
}

function renderChats(chats) {
  byId("chat-list").replaceChildren(...chats.map((chat) => {
    const element = button(chat.title || "Unbenannter Chat", () => select("chat", chat));
    element.id = "chat-" + chat.tab_id;
    const status = chat.online ? (chat.generating ? "Antwort läuft" : "Verbunden") : "Offline";
    element.append(node("span", status, "chat-status meta"));
    if (selection?.tab_id === chat.tab_id && selection.conversation_id === chat.conversation_id) {
      element.setAttribute("aria-current", "page");
    }
    return element;
  }));
  if (!chats.length) byId("chat-list").append(node("p", "Kein Chat verbunden.", "muted"));
}

function renderPending(pending, chats, elementId = "pending") {
  const container = byId(elementId);
  container.replaceChildren(...pending.map((item) => {
    const card = node("article", "", "card");
    const chat = chats.find((entry) => entry.conversation_id === item.conversation_id);
    card.append(node("span", item.label, "pill warning"), node("h3", item.chat_title || "Unbenannter Chat"));
    const inputKind = {
      FILE_UPLOAD: "Datei hochladen", APPROVAL: "Freigabe erteilen", DECISION: "Entscheidung treffen",
      INFORMATION: "Information ergänzen", MANUAL_STEP: "Schritt selbst durchführen",
    };
    if (inputKind[item.required_input_kind]) card.append(node("p", inputKind[item.required_input_kind], "meta"));
    card.append(node("p", item.required_input || item.suggested_next_step || item.title, "message"));
    const actions = node("div", "", "actions");
    if (chat) actions.append(button("Chat öffnen", () => select("chat", chat)));
    actions.append(actionButton("Als gesehen markieren", "pending/" + encodeURIComponent(item.task_id) + "/ack", {}));
    card.append(actions);
    return card;
  }));
  if (!pending.length && elementId === "pending") container.append(node("p", "Derzeit ist keine Eingabe oder Prüfung offen.", "card muted"));
  if (pending.length && elementId === "archive") {
    container.prepend(actionButton("Angezeigte Hinweise als gesehen markieren", "pending/ack",
      {task_ids: pending.map((item) => item.task_id)}));
  }
}

function renderRuns(runs) {
  byId("runs").replaceChildren(...runs.map((run) => {
    const card = node("article", "", "card");
    let status = "Überwachung läuft";
    let warning = false;
    if (run.status === "completed") {
      status = run.conclusion === "success" ? "Erfolgreich" : "Abgeschlossen · " + (run.conclusion || "unbekannt");
      warning = run.conclusion !== "success";
    } else if (run.status === "ERROR") {
      status = "GitHub-Abfrage fehlgeschlagen";
      warning = true;
    } else if (!run.active) {
      status = "Pausiert";
    }
    const runLink = link(run.url, "Run auf GitHub öffnen");
    card.append(node("span", status, warning ? "pill warning" : "pill"),
      node("h3", run.name || run.url.split("/").slice(3, 5).join("/")));
    if (run.error) card.append(node("p", run.error, "meta"));
    if (runLink) card.append(runLink);
    return card;
  }));
  if (!runs.length) byId("runs").append(node("p", "Noch kein GitHub-Run in der Überwachung.", "card muted"));
}

function renderOverview(data) {
  const chats = [...data.chats].sort((a, b) => a.tab_id - b.tab_id);
  const newChatsKey = JSON.stringify(chats);
  const newPendingKey = JSON.stringify([data.pending, data.archived]);
  const newRunsKey = JSON.stringify([data.runs, data.pull_results]);
  const newActivityKey = JSON.stringify(data.reply_history);
  const chatsChanged = chatsKey !== newChatsKey;
  if (chatsChanged) renderChats(chats);
  if (chatsChanged || pendingKey !== newPendingKey) {
    renderPending(data.pending, chats);
    renderPending(data.archived, chats, "archive");
    byId("archived").hidden = !data.archived.length;
  }
  if (runsKey !== newRunsKey) {
    renderRuns(data.runs);
    if (!data.runs.length && data.pull_results.length) byId("runs").replaceChildren();
    byId("pull-results").replaceChildren(...data.pull_results.map(pullCard));
  }
  if (activityKey !== newActivityKey) renderReplies(byId("reply-history"), data.reply_history);
  chatsKey = newChatsKey;
  pendingKey = newPendingKey;
  runsKey = newRunsKey;
  activityKey = newActivityKey;
  byId("targets").textContent = data.ssh_targets.join(", ") || (data.ssh_test_prompt
    ? "Keine realen SSH-Ziele konfiguriert." : "Keine Zielliste geladen. Starte den Worker mit --targets.");
  byId("ssh-test-guide").hidden = !data.ssh_test_prompt;
  const prompt = byId("ssh-test-prompt");
  if (prompt.value !== (data.ssh_test_prompt || "")) prompt.value = data.ssh_test_prompt || "";
}

const checkLabels = {
  success: "Erfolgreich", failure: "Fehlgeschlagen", pending: "Läuft",
  missing: "Wartet auf Checks", unavailable: "Abfrage fehlgeschlagen", incomplete: "Checkliste unvollständig",
  cancelled: "Abgebrochen", skipped: "Übersprungen", neutral: "Neutral", unknown: "Ergebnis offen",
  paused: "Pausiert",
};

function pullCard(pull) {
  const match = /\/pull\/([0-9]+)\/checks$/.exec(pull.url);
  const card = node("article", "", "card turn");
  card.append(node("h3", "PR #" + (match?.[1] || "?") + (pull.chat_title ? " · " + pull.chat_title : "")));
  card.append(node("span", checkLabels[pull.state], pull.state === "failure" ? "pill warning" : "pill"));
  if (pull.head_sha) card.append(node("p", "Commit " + pull.head_sha.slice(0, 12), "meta"));
  for (const check of pull.checks) {
    const row = node("p", "", "turn");
    const checkLink = link(check.run_url, check.name);
    row.append(checkLink || node("span", check.name), node("span",
      " · " + (checkLabels[check.state] || "Unbekannt") + (check.required ? " · Erforderlich" : ""), "meta"));
    card.append(row);
  }
  const checksLink = link(pull.url, "PR-Checks öffnen");
  if (checksLink) card.append(checksLink);
  return card;
}

function renderReplies(container, replies) {
  const states = {
    READY: "In Warteschlange", SENDING: "Versand läuft", SENT: "Im Chat angekommen",
    FAILED: "Versand fehlgeschlagen", CANCELLED: "Abgebrochen",
  };
  container.replaceChildren(...replies.map((reply) => {
    const row = node("p", "„" + reply.text + "“ · " + (states[reply.status] || reply.status), "turn");
    const when = new Date(reply.updated_at * 1000).toLocaleString("de-DE");
    row.append(node("span", " · " + reply.title + " · " + when, "meta"));
    return row;
  }));
  if (!replies.length) container.append(node("p", "Noch keine Kurzantwort übermittelt.", "muted"));
}

function renderSsh(preview, answer, endpoint) {
  const section = byId("chat-ssh");
  section.hidden = !preview;
  section.replaceChildren();
  if (!preview) return;
  section.append(node("h2", "SSH-Vorschau"), node("span",
    preview.test ? "SSH-Testziel · Offline-Simulation" : "Prüfmodus · Ausführung gesperrt", "pill warning"));
  if (preview.advisory) {
    section.append(node("p", "Befehle aus der Chat-Antwort", "meta"));
    for (const command of preview.commands) {
      section.append(node("span", riskLabel(command.risk), command.risk === "LOW" ? "pill" : "pill warning"),
        node("pre", command.text), node("p", command.reason, "meta"));
    }
    return;
  }
  if (preview.error) {
    const explanation = {
      host_not_allowlisted: "Das SSH-Ziel steht nicht in der konfigurierten Zielliste.",
      invalid_host_key: "Der konfigurierte öffentliche Hostschlüssel ist ungültig.",
      invalid_target_identity: "Der konfigurierte Host- oder Benutzername ist ungültig.",
    };
    section.append(node("p", explanation[preview.error] || "Der SSH-Auftrag entspricht nicht dem Batch-Format."),
      node("p", preview.error, "meta"));
    return;
  }
  if (preview.description) section.append(node("p", preview.description));
  const data = node("dl");
  for (const [label, value] of [
    ["Auftrag", preview.request_id],
    ["Ziel " + preview.host_id, preview.username + "@" + preview.hostname + ":" + preview.port],
    [preview.test ? "Synthetischer Hostschlüssel" : "SSH-Hostschlüssel", preview.fingerprint],
    ["Arbeitsverzeichnis", preview.working_directory],
  ]) {
    const pair = node("div");
    pair.append(node("dt", label), node("dd", value));
    data.append(pair);
  }
  if (preview.test) {
    const {supported, status, result} = preview.test;
    if (result) {
      section.append(node("h3", "Simuliertes Ergebnis"),
        node("p", result.status === "SUCCEEDED" ? "Simulation erfolgreich" : "Simulation fehlgeschlagen", "pill"));
      for (const command of result.commands) {
        section.append(node("p", command.id + " · Exitcode " + command.exit_code, "meta"));
        if (command.stdout) section.append(node("pre", command.stdout));
        if (command.stderr) section.append(node("pre", command.stderr));
      }
    } else if (!supported) {
      section.append(node("p", "Im Testmodus verfügbar sind uptime, df -h, free -h und zfs list.", "turn"));
    } else if (status === "UNKNOWN" || status === "RUNNING") {
      section.append(node("p", "Der frühere Test hat kein bestätigtes Ergebnis. Fordere eine neue Antwort im Testchat an.", "turn"));
    } else {
      section.append(actionButton("Probe simulieren", endpoint + "/ssh-test", {
        message_id: answer.message_id, sha256: answer.sha256, batch_sha256: preview.batch_sha256,
      }, true));
    }
  }
  section.append(data);
  for (const command of preview.commands) {
    section.append(node("h3", command.id + " · " + command.timeout + " s"),
      node("span", riskLabel(command.risk), command.risk === "LOW" ? "pill" : "pill warning"),
      node("pre", command.text), node("p", command.reason, "meta"));
  }
  const fingerprints = node("details", "", "turn");
  fingerprints.append(node("summary", "Prüfsummen"),
    node("p", "Batch SHA-256 " + preview.batch_sha256, "meta"),
    node("p", "Chat-Antwort SHA-256 " + preview.answer_sha256, "meta"));
  section.append(fingerprints);
}

function riskLabel(risk) {
  return {LOW: "Niedriges Risiko", MEDIUM: "Mittleres Risiko", HIGH: "Hohes Risiko", UNKNOWN: "Risiko ungeklärt"}[risk] || "Risiko ungeklärt";
}

function updateDraftButton() {
  byId("submit-chat-draft").disabled = !draftContext?.available || !byId("chat-draft").value.trim();
}

function renderComposer(detail, endpoint) {
  const answer = detail.answer;
  const pending = ["AWAITING_APPROVAL", "READY", "SENDING"].includes(detail.draft_status);
  draftContext = detail.current && answer ? {
    endpoint, message_id: answer.message_id, sha256: answer.sha256, available: !pending,
  } : null;
  const status = {SENT: "Der frühere Entwurf wurde im Chat zugestellt.",
    FAILED: "Der frühere Entwurf konnte nicht zugestellt werden.",
    CANCELLED: "Der frühere Entwurf wurde verworfen."}[detail.draft_status];
  byId("chat-draft-status").textContent = pending
    ? "Entwurf wartet im Bridge-Popup auf Bestätigung."
    : draftContext ? status || "Bestätige den Versand anschließend im Bridge-Popup."
      : "Zum Übergeben braucht der Chat eine aktuelle abgeschlossene Antwort.";
  updateDraftButton();
}

function putSshResult(text) {
  const editor = byId("chat-draft");
  if (!editor.value.trim()) {
    editor.value = text;
    updateDraftButton();
    return;
  }
  const container = byId("ssh-draft-result");
  container.hidden = false;
  container.replaceChildren(node("pre", text), button("SSH-Ausgabe an Entwurf anhängen", () => {
    const combined = editor.value + "\n\n" + text;
    if (combined.length > editor.maxLength) {
      report("Kürze den Entwurf vor dem Anhängen.");
      return;
    }
    editor.value = combined;
    container.hidden = true;
    container.replaceChildren();
    updateDraftButton();
  }));
}

function renderDiagnostics(detail, endpoint) {
  const section = byId("chat-diagnostic");
  const commands = detail.diagnostic_commands;
  const targets = detail.diagnostic_targets;
  const key = JSON.stringify([endpoint, detail.answer?.sha256, commands, targets]);
  if (key === diagnosticKey) return;
  diagnosticKey = key;
  section.replaceChildren();
  section.hidden = !commands.length;
  if (!commands.length) return;

  const source = node("pre");
  const command = node("select");
  command.setAttribute("aria-label", "Befehl");
  commands.forEach((entry, index) => {
    const option = node("option", (entry.sudo ? "sudo " : "") + entry.command);
    option.value = index;
    command.append(option);
  });
  const target = node("select");
  target.setAttribute("aria-label", "SSH-Ziel");
  target.append(node("option", "Ziel auswählen"));
  target.options[0].value = "";
  targets.forEach(({alias, destination}) => {
    const option = node("option", destination ? alias + " · " + destination : alias + " · nicht eingerichtet");
    option.value = alias;
    option.disabled = !destination;
    target.append(option);
  });
  const password = node("input");
  password.type = "password";
  password.autocomplete = "off";
  password.maxLength = 1024;
  const passwordLabel = node("label", "Sudo-Passwort");
  passwordLabel.append(password);
  let running = false;
  const run = button("SSH-Befehl ausführen", async () => {
    const selected = commands[Number(command.value)];
    const destination = target.options[target.selectedIndex].text;
    if (!confirm(destination + "\n\n" + selected.execution + "\n\nAusführen?")) return;
    const origin = draftContext;
    const chosenChat = selection;
    if (!origin || origin.endpoint !== endpoint) return;
    const secret = password.value;
    password.value = "";
    running = true;
    update();
    try {
      const result = await request(endpoint + "/ssh-diagnostic", {
        message_id: origin.message_id, sha256: origin.sha256, target: target.value,
        command_id: selected.id, confirmation: crypto.randomUUID(), password: secret,
      });
      if (selection === chosenChat && draftContext?.sha256 === origin.sha256) {
        putSshResult(result.text);
        report("SSH-Ausgabe steht im Antwortentwurf.");
      }
    } catch (error) {
      if (selection === chosenChat) report(error.message);
    } finally {
      running = false;
      update();
    }
  }, true);
  function update() {
    const selected = commands[Number(command.value)];
    source.textContent = selected.source;
    passwordLabel.hidden = !selected.sudo;
    run.disabled = running || !target.value || (selected.sudo && !password.value);
    target.disabled = command.disabled = password.disabled = running;
  }
  command.addEventListener("change", () => { password.value = ""; update(); });
  target.addEventListener("change", () => { password.value = ""; update(); });
  password.addEventListener("input", update);
  update();
  section.append(node("h2", "SSH-Diagnose"), command, source, target, passwordLabel, run);
}

function renderDetail(detail, endpoint) {
  const view = detail.view;
  byId("chat-title").textContent = detail.title || "Unbenannter Chat";
  const task = byId("task");
  task.replaceChildren(node("h2", view.headline), node("p", view.next_step, "message"));
  if (detail.task?.reason) task.append(node("p", detail.task.reason, "muted message"));
  const previewed = new Set(detail.ssh?.advisory ? detail.ssh.commands.map(command => command.text) : []);
  const commands = detail.ssh && !detail.ssh.advisory && !detail.ssh.error ? [] : detail.task?.commands || [];
  for (const command of commands.filter(command => !previewed.has(command.text))) {
    task.append(node("span", riskLabel(command.risk), "pill"),
      node("pre", command.text), node("p", command.risk_reason, "meta"));
  }
  const actions = node("div", "", "actions");
  const runLink = link(view.url, view.url?.endsWith("/checks") ? "PR-Checks öffnen" : "Run auf GitHub öffnen");
  const answer = detail.answer;
  if (detail.current && answer) {
    const origin = {message_id: answer.message_id, sha256: answer.sha256};
    if (view.can_approve) actions.append(actionButton(view.button, endpoint + "/action",
      {...origin, kind: "watch_ci", url: view.url}, true));
    if (!["QUEUED", "ANALYZING"].includes(detail.task?.status)) {
      actions.append(actionButton("Antwort analysieren", endpoint + "/action", {...origin, kind: "analyse"}));
    }
  }
  if (runLink) actions.append(runLink);
  if (actions.childElementCount) task.append(actions);
  if (detail.pull_result) task.append(pullCard(detail.pull_result));
  const replyCard = byId("chat-replies");
  const label = node("label", "", "check-label");
  const checkbox = node("input");
  checkbox.type = "checkbox";
  checkbox.checked = detail.auto_reply;
  checkbox.disabled = !detail.online;
  checkbox.addEventListener("change", async () => {
    checkbox.disabled = true;
    try {
      await request(endpoint + "/auto-reply", {enabled: checkbox.checked});
      report("Autoantwort-Einstellung gespeichert.");
    } catch (error) {
      checkbox.checked = detail.auto_reply;
      report(error.message);
    } finally {
      checkbox.disabled = false;
      refresh();
    }
  });
  label.append(checkbox, node("span", "Autoantwort für diesen Chat"));
  replyCard.replaceChildren(node("h2", "Kurzantworten"), label);
  if (detail.current && answer && detail.reply_suggestion) {
    const suggestion = detail.reply_suggestion;
    replyCard.append(node("p", "Vorschlag „" + suggestion + "“", "turn"),
      actionButton("„" + suggestion + "“ senden", endpoint + "/action", {
        kind: "send_reply", message_id: answer.message_id, sha256: answer.sha256, text: suggestion,
      }, true));
  }
  const replies = node("div");
  renderReplies(replies, detail.reply_history);
  replyCard.append(replies);
  byId("turns").replaceChildren(...detail.messages.map((message) => {
    const item = node("article", "", "turn");
    item.append(node("h3", message.role === "assistant" ? "ChatGPT" : "Du"),
      node("p", message.text, "message"));
    return item;
  }));
  byId("history").hidden = !detail.messages.length;
  renderSsh(detail.ssh, answer, endpoint);
  renderComposer(detail, endpoint);
  renderDiagnostics(detail, endpoint);
}

async function refresh() {
  if (!token || sessionRequired) return;
  if (refreshing) {
    refreshAgain = true;
    return;
  }
  refreshing = true;
  try {
    const data = await request("overview");
    renderOverview(data);
    const chat = selection;
    if (chat) {
      if (!data.chats.some((entry) => entry.tab_id === chat.tab_id && entry.conversation_id === chat.conversation_id)) {
        select("overview");
        report("Der ausgewählte Chat ist nicht mehr verfügbar.");
        return;
      }
      const endpoint = "chats/" + chat.tab_id + "/" + encodeURIComponent(chat.conversation_id);
      const detail = await request(endpoint);
      if (selection === chat && detailKey !== JSON.stringify(detail)) {
        detailKey = JSON.stringify(detail);
        renderDetail(detail, endpoint);
      }
    }
    connection.textContent = "Lokal verbunden";
  } catch (error) {
    connection.textContent = "Verbindung unterbrochen";
    report(error.message);
  } finally {
    refreshing = false;
    if (refreshAgain) {
      refreshAgain = false;
      refresh();
    }
  }
}

byId("open-overview").addEventListener("click", () => select("overview"));
byId("open-ssh").addEventListener("click", () => select("ssh"));
byId("chat-draft").addEventListener("input", updateDraftButton);
byId("submit-chat-draft").addEventListener("click", async () => {
  const origin = draftContext;
  const chat = selection;
  const editor = byId("chat-draft");
  const text = editor.value;
  if (!origin?.available || !text.trim()) return;
  origin.available = false;
  updateDraftButton();
  try {
    await request(origin.endpoint + "/draft", {message_id: origin.message_id, sha256: origin.sha256, text});
    if (selection === chat && editor.value === text) editor.value = "";
    if (selection === chat) report("Entwurf angelegt. Öffne das Bridge-Popup und bestätige den Versand.");
  } catch (error) {
    origin.available = true;
    if (selection === chat) report(error.message);
  } finally {
    updateDraftButton();
    refresh();
  }
});
if (token) {
  refresh();
  setInterval(refresh, 3000);
} else {
  connection.textContent = "Sitzung fehlt";
  report("Öffne den im Worker angezeigten Startlink für diese Sitzung.");
}
