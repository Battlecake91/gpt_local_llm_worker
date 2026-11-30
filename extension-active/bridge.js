(() => {
  "use strict";
  if (globalThis.activeChatBridgeLoaded) return;
  globalThis.activeChatBridgeLoaded = true;
  const ASSISTANT = '[data-message-author-role="assistant"],[data-content-search-unit-key$=":assistant"]';
  const USER = '[data-message-author-role="user"],[data-content-search-unit-key$=":user"]';
  const STOP = '[data-testid="stop-button"],button[aria-label="Stop generating"],button[aria-label="Stop streaming"],' +
    'button[aria-label="Stop"],button[aria-label="Generierung stoppen"],button[aria-label="Stoppen"],' +
    'button[aria-label="Antwortgenerierung stoppen"],button[aria-label="Antwort abbrechen"]';
  const TURN = '[data-testid^="conversation-turn-"]';
  const ANSWER_ACTION = 'button[data-testid="copy-turn-action-button"],' +
    'button[data-testid="good-response-turn-action-button"],button[data-testid="bad-response-turn-action-button"]';
  const STREAMING = '[aria-busy="true"],[data-is-streaming="true"],[data-streaming="true"],.result-streaming';
  const COMPOSER = 'form[data-chatgpt-composer] [contenteditable="true"][role="textbox"],' +
    '#prompt-textarea[contenteditable="true"],[data-testid="composer-rich-text-input"][contenteditable="true"],' +
    'textarea#prompt-textarea';
  const SEND = 'button[data-testid="send-button"],button[aria-label="Send prompt"],' +
    'button[aria-label="Send message"],button[aria-label="Send"],button[aria-label="Prompt senden"],' +
    'button[aria-label="Nachricht senden"],button[aria-label="Senden"],button[aria-label="Nachricht abschicken"]';
  const MAX_MESSAGES = 500;
  const MAX_TEXT = 256000;
  const STABLE_MS = 650;
  const SYNC_DELAY_MS = 220;
  let lastContent = "";
  let stability = 0;
  let lastRoute = conversation();
  let pending = false;
  let documentNonce = globalThis.crypto?.randomUUID?.();
  let observing = false;
  let observationVersion = 0;
  let sawStop = false;
  let generation = null;
  let marker = null;
  let lastSettled = "";
  let tailAnchor = "";
  let newPrompt = null;
  let submission = null;
  let draftInput = null;
  let cancelledPrompt = null;
  let fallbackCancelled = false;
  let cancelledId = null;
  let cancelledContent = null;
  const attempted = new Set();
  let sending = false;

  function resetRoute() {
    const route = conversation();
    if (route === lastRoute) return;
    lastRoute = route;
    documentNonce = globalThis.crypto?.randomUUID?.();
    lastContent = "";
    lastSettled = "";
    stability = 0;
    observing = false;
    sawStop = false;
    generation = null;
    marker = null;
    tailAnchor = "";
    newPrompt = null;
    submission = null;
    draftInput = null;
    cancelledPrompt = null;
    fallbackCancelled = false;
    cancelledId = null;
    cancelledContent = null;
  }

  function conversation() {
    try {
      const url = new URL(location.href);
      const match = url.origin === "https://chatgpt.com" &&
        url.pathname.match(/^(?:\/c|\/g\/g-p-[a-zA-Z0-9-]+\/c)\/([a-zA-Z0-9-]+)\/?$/);
      return match ? match[1] : null;
    } catch { return null; }
  }

  function role(node) {
    const legacy = node.getAttribute("data-message-author-role");
    if (legacy === "user" || legacy === "assistant") return legacy;
    const key = node.getAttribute("data-content-search-unit-key") || "";
    return key.endsWith(":assistant") ? "assistant" :
      key.endsWith(":user") ? "user" : null;
  }

  function visible(element) {
    if (element.hidden || element.closest('[hidden],[inert],[aria-hidden="true"]') ||
        !element.getClientRects().length) return false;
    const visibility = getComputedStyle(element).visibility;
    return visibility !== "hidden" && visibility !== "collapse";
  }

  function stopVisible() {
    return [...document.querySelectorAll(STOP)].some(activeButton);
  }

  function activeButton(button) {
    return !button.disabled && button.getAttribute?.("aria-disabled") !== "true" && visible(button);
  }

  const signatureOf = message => message ? message.message_id + "\0" + message.text : "";
  const promptText = text => text.replace(/\s+/g, " ").trim();

  function startObserving(data) {
    resetRoute();
    if (observing || !data || data.conversation_id !== lastRoute || data.document_nonce !== documentNonce) return;
    observing = true;
    const last = data.messages.at(-1);
    tailAnchor = signatureOf(last);
    lastSettled = last?.role === "assistant" ? tailAnchor : "";
    sawStop = data.generating || stopVisible();
    if (sawStop) queueSync();
  }

  function trackPrompt(messages) {
    if (newPrompt && !messages.some(message => signatureOf(message) === newPrompt)) newPrompt = null;
    if (!tailAnchor) return;
    const index = messages.findIndex(message => signatureOf(message) === tailAnchor);
    if (index < 0) return;
    const prompt = messages.slice(index + 1).findLast(message => message.role === "user");
    if (!prompt?.stable_id) return;
    newPrompt = signatureOf(prompt);
    const now = Date.now();
    if (!submission?.prompt && draftInput && now <= draftInput.expires &&
        promptText(prompt.text) === draftInput.text) {
      // A pasted or typed draft can be submitted through a control we do not
      // recognize. Require the matching new turn and evidence it left the editor.
      const composer = visibleComposer();
      if (composer && !promptText(composerText(composer))) {
        submission = {prompt:newPrompt};
        draftInput = null;
      }
    }
    if (submission && !submission.prompt && now <= submission.expires &&
        promptText(prompt.text) === submission.text) submission.prompt = newPrompt;
  }

  function snapshot() {
    resetRoute();
    const id = conversation();
    if (!id) return null;
    const turns = [...document.querySelectorAll(ASSISTANT + "," + USER)].slice(-MAX_MESSAGES);
    const wrappers = new Set(turns.map(node => node.parentElement?.closest(
      role(node) === "assistant" ? ASSISTANT : USER)).filter(Boolean));
    const messages = turns.filter(node => !wrappers.has(node)).map((node, i) => {
      const r = role(node);
      const bubble = r === "user" ?
        (node.querySelector('[data-user-message-bubble="true"]') || node) : node;
      const text = r === "assistant"
        ? globalThis.BridgeExtractor.extract(bubble)
        : (bubble.innerText ?? bubble.textContent ?? "").replace(/\r\n?/g, "\n");
      const turn = node.closest?.(TURN) || node;
      const turnId = /^conversation-turn-\d+$/.test(turn.getAttribute("data-testid") || "")
        ? turn.getAttribute("data-testid") : null;
      const sourceId = node.getAttribute("data-message-id") ||
        node.getAttribute("data-content-search-unit-key") ||
        node.getAttribute("data-chatgpt-search-unit-key") ||
        (turnId ? turnId + ":" + r : "");
      return {role: r, message_id: (sourceId || r + ":" + i).slice(0,512),
        text: text.slice(0,MAX_TEXT), complete: r === "user", stable_id: Boolean(sourceId), turn};
    }).filter(m => m.role && m.text.trim().length);
    const last = messages.at(-1);
    const finalAssistant = last?.role === "assistant";
    const generating = Boolean(stopVisible() || (finalAssistant &&
      (last.turn.matches?.(STREAMING) || last.turn.querySelector?.(STREAMING))));
    const signature = finalAssistant ? signatureOf(last) : "";
    stability = !generating && finalAssistant && signature === lastContent
      ? Math.min(stability + 1, 10) : 0;
    lastContent = signature;
    const now = Date.now();
    if (observing) {
      trackPrompt(messages);
      if (generating || sawStop) {
        if (!generation) generation = {baseline:lastSettled, cancelled:false};
        generation.sawStop = true;
        generation.quietSince = null;
        generation.finalSignature = undefined;
        sawStop = false;
        marker = null;
      }
    }
    const pairedPrompt = finalAssistant && messages.findLast(message => message.role === "user");
    const freshPair = Boolean(newPrompt && pairedPrompt && signatureOf(pairedPrompt) === newPrompt);
    const observedPrompt = freshPair && last.stable_id &&
      submission?.prompt === newPrompt &&
      (!fallbackCancelled || (cancelledPrompt && cancelledPrompt !== newPrompt));
    const answerActions = observing && !generating && observedPrompt &&
      [...(last.turn.querySelectorAll?.(ANSWER_ACTION) || [])].some(activeButton);
    if (answerActions && !generation) generation = {baseline:lastSettled, cancelled:false};
    if (!generating && generation && (generation.sawStop || generation.cancelled || answerActions)) {
      if (generation.finalSignature !== signature) {
        generation.finalSignature = signature;
        generation.quietSince = now;
      }
      if (generation.cancelled && finalAssistant && signature !== generation.baseline) {
        cancelledId = last.message_id;
        cancelledContent = signature;
      }
      if (finalAssistant && stability >= 1 && now - generation.quietSince >= STABLE_MS) {
        if (!generation.cancelled && last.stable_id &&
            (freshPair || (signature !== generation.baseline &&
              generation.baseline.split("\0", 2)[1] !== last.text))) {
          cancelledId = null;
          marker = signature;
          fallbackCancelled = false;
          cancelledPrompt = null;
        }
        if (marker === signature || generation.cancelled) {
          tailAnchor = signature;
          newPrompt = null;
          submission = null;
          draftInput = null;
        }
        generation = null;
      }
      if (!finalAssistant && now - generation?.quietSince >= STABLE_MS) generation = null;
      if (generation) queueSync(STABLE_MS - (now - generation.quietSince));
    } else if (generation && !generating) {
      generation = null;
    }
    if (finalAssistant && !generating && (stability >= 2 || marker === signature) && !generation) {
      if (signature !== cancelledContent && last.message_id !== cancelledId) last.complete = true;
      lastSettled = signature;
      if (observing && !newPrompt) tailAnchor = signature;
    } else if (finalAssistant && !generating && !generation) {
      queueSync();
    }
    for (const m of messages.slice(0, -1))
      if (m.role === "assistant") m.complete = m.message_id !== cancelledId;
    return {conversation_id:id,title:document.title.slice(0,200),
      generating,messages:messages.map(({stable_id, turn, ...message}) => message),document_nonce:documentNonce,
      ...(observing && document.readyState === "complete" ?
        {capture_state: fallbackCancelled && (!cancelledPrompt || cancelledPrompt === newPrompt ||
          cancelledPrompt === signatureOf(pairedPrompt || last)) ? "cancelled" : "tracking"} : {}),
      ...(marker === signature && messages.at(-1)?.complete ?
        {completed_message_id:messages.at(-1).message_id} : {}),
      ...(observedPrompt && last.complete && !generation && marker !== signature ?
        {observed_prompt_id:pairedPrompt.message_id} : {})};
  }

  async function sync() {
    const data = snapshot();
    if (!data) return;
    const version = observationVersion;
    const response = await chrome.runtime.sendMessage({type:"ACTIVE_CHAT_SNAPSHOT",snapshot:data}).catch(()=>null);
    if (response?.observe && version === observationVersion) startObserving(data);
    const completed = data.messages.at(-1);
    if (data.completed_message_id && response?.ok && response.status !== "busy" &&
        marker === signatureOf(completed)) marker = null;
    else if (data.completed_message_id && marker === signatureOf(completed)) queueSync(650);
  }

  function queueSync(delay=SYNC_DELAY_MS) {
    if (pending) return;
    pending = true;
    setTimeout(() => { pending = false; void sync(); }, Math.max(delay, 80));
  }

  function sendGuard(job) {
    resetRoute();
    if (job.conversation_id !== conversation()) return "tab_closed_or_changed";
    if (!documentNonce || job.document_nonce !== documentNonce || !observing)
      return "document_changed";
    return stopVisible() ? "generation_active" : "";
  }

  function composerText(composer) {
    return (composer.value ?? composer.innerText ?? "").replace(/\r\n?/g, "\n");
  }

  function visibleComposer() {
    const composers = [...document.querySelectorAll(COMPOSER)].filter(visible);
    return composers.length === 1 ? composers[0] : null;
  }

  function sendButtonFor(composer) {
    const form = composer.form || composer.closest("form");
    const candidates = [...document.querySelectorAll(SEND + ",button#composer-submit-button")]
      .filter(button => {
        if (!activeButton(button) || button.matches?.(STOP)) return false;
        const owner = button.form || button.closest("form");
        if (owner && owner !== form) return false;
        const known = button.getAttribute("data-testid") === "send-button";
        const submit = button.id === "composer-submit-button" &&
          (button.matches?.(SEND) || (form && owner === form && button.type === "submit"));
        return known || submit || (form && owner === form && button.matches?.(SEND));
      });
    const composerSubmit = candidates.filter(button => button.id === "composer-submit-button");
    const eligible = composerSubmit.length ? composerSubmit : candidates;
    return eligible.length === 1 ? eligible[0] : null;
  }

  function rememberSubmission(text) {
    const input = promptText(text);
    if (!observing || !input || stopVisible()) return;
    tailAnchor = signatureOf(snapshot()?.messages.at(-1));
    newPrompt = null;
    draftInput = null;
    fallbackCancelled = false;
    cancelledPrompt = null;
    submission = {text:input, expires:Date.now() + 10000};
  }

  function userTurns() {
    return [...document.querySelectorAll(USER)].map(node => ({
      id: node.getAttribute("data-message-id") || node.getAttribute("data-content-search-unit-key"),
      text: (node.querySelector('[data-user-message-bubble="true"]') || node).innerText ?? "",
    }));
  }

  async function sendDraft(job) {
    const fail = error => ({status:"FAILED", error});
    if (sending || attempted.has(job.job_id)) return fail("delivery_uncertain");
    const guard = sendGuard(job);
    if (guard) return fail(guard);
    const currentOrigin = () => {
      const messages = snapshot()?.messages;
      if (!job.latest_only) return messages?.find(message => message.message_id === job.message_id);
      const latest = messages?.at(-1);
      return latest?.role === "assistant" && latest.complete && latest.message_id === job.message_id
        ? latest : null;
    };
    const origin = currentOrigin();
    if (!origin?.complete) return fail("origin_message_changed");
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(origin.text));
    const hash = Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, "0")).join("");
    const afterDigest = sendGuard(job);
    if (afterDigest) return fail(afterDigest);
    if (hash !== job.answer_sha256 || currentOrigin()?.text !== origin.text)
      return fail("origin_message_changed");
    if (sending || attempted.has(job.job_id)) return fail("delivery_uncertain");
    const composer = visibleComposer();
    if (!composer || !(composer.isContentEditable || composer.tagName === "TEXTAREA") ||
        composer.disabled || composer.readOnly || composer.getAttribute("aria-disabled") === "true")
      return fail("composer_unavailable");
    if (composerText(composer).trim()) return fail("composer_not_empty");
    attempted.add(job.job_id);
    sending = true;
    let clicked = false;
    try {
      const before = new Set(userTurns().map(turn => turn.id).filter(Boolean));
      composer.focus();
      if (!document.execCommand("insertText", false, job.text)) return fail("composer_unavailable");
      for (let i = 0; i < 60; i++) {
        const error = sendGuard(job);
        if (error) return fail(error);
        if (!composer.isConnected || composer !== visibleComposer() ||
            composerText(composer) !== job.text) return fail("composer_unavailable");
        const button = sendButtonFor(composer);
        if (button) {
          if (currentOrigin()?.text !== origin.text) return fail("origin_message_changed");
          rememberSubmission(job.text);
          clicked = true;
          button.click();
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!clicked) return fail("send_unavailable");
      for (let i = 0; i < 80; i++) {
        resetRoute();
        if (conversation() !== job.conversation_id || documentNonce !== job.document_nonce)
          return fail("delivery_uncertain");
        const turn = userTurns().find(item => item.id && !before.has(item.id) &&
          item.text.replace(/\r\n?/g, "\n").trim() === job.text.trim());
        if (turn && !composerText(composer).trim())
          return {status:"SENT", observed_message_id:turn.id};
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      return fail("confirmation_missing");
    } catch {
      return fail(clicked ? "delivery_uncertain" : "composer_unavailable");
    } finally {
      if (!clicked && !sendGuard(job) && composer.isConnected &&
          composerText(composer) === job.text && document.activeElement === composer) {
        document.execCommand("selectAll");
        if (!sendGuard(job)) document.execCommand("delete");
      }
      sending = false;
    }
  }
  new MutationObserver(() => {
    resetRoute();
    // Sample immediately, even if sending the full snapshot is debounced.
    if (observing && !sawStop && stopVisible()) sawStop = true;
    queueSync();
  }).observe(document.documentElement, {
    subtree:true, childList:true, characterData:true,
    attributes:true, attributeFilter:["data-message-author-role","data-content-search-unit-key",
      "data-message-id","aria-label","aria-disabled","aria-hidden","aria-busy","data-is-streaming","data-streaming",
      "disabled","inert","data-testid","class","hidden","style"]
  });
  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    if (msg.type === "ACTIVE_SEND_DRAFT" && sender.id === chrome.runtime.id) {
      void sendDraft(msg.job).then(reply, () => reply({status:"FAILED",error:"delivery_uncertain"}));
      return true;
    }
    if (msg.type === "ACTIVE_REQUEST_SNAPSHOT") {
      if (msg.observe === false && msg.conversation_id === conversation()) {
        observing = false;
        observationVersion++;
        sawStop = false;
        generation = null;
        marker = null;
        tailAnchor = "";
        newPrompt = null;
        submission = null;
        draftInput = null;
        cancelledPrompt = null;
        fallbackCancelled = false;
      }
      const data = snapshot();
      if (msg.observe === true && data?.conversation_id === msg.conversation_id) startObserving(data);
      reply({snapshot:data});
      return;
    }
  });
  document.addEventListener?.("click", event => {
    resetRoute();
    if (!event.isTrusted || !observing) return;
    if (event.target.closest?.(STOP)) {
      const current = snapshot();
      if (!generation) generation = {baseline:lastSettled};
      generation.cancelled = true;
      marker = null;
      fallbackCancelled = true;
      cancelledPrompt = signatureOf(current?.messages.findLast(message => message.role === "user"));
      submission = null;
      draftInput = null;
      queueSync();
      return;
    }
    const button = event.target.closest?.(SEND);
    const composer = button && activeButton(button) && visibleComposer();
    if (composer && composer.closest("form") === button.closest("form"))
      rememberSubmission(composerText(composer));
  }, true);
  document.addEventListener?.("keydown", event => {
    resetRoute();
    if (!event.isTrusted || event.key !== "Enter" || event.shiftKey || event.ctrlKey ||
        event.metaKey || event.altKey || event.isComposing) return;
    const composer = visibleComposer();
    if (composer?.contains(event.target)) rememberSubmission(composerText(composer));
  }, true);
  document.addEventListener?.("input", event => {
    resetRoute();
    if (!event.isTrusted || !observing) return;
    const composer = visibleComposer();
    if (!composer?.contains(event.target)) return;
    const text = promptText(composerText(composer));
    draftInput = text ? {text, expires:Date.now() + 300000} : null;
  }, true);
  window.addEventListener("popstate",queueSync);
  window.addEventListener("hashchange",queueSync);
  // Periodic snapshot also works if the DOM mutates before the extension starts.
  setInterval(() => { void sync(); }, 3000);
  queueSync();
})();
