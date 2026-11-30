/* Opt-in transport only. No LLM or SSH logic in browser. */
const BASE = "http://127.0.0.1:8766";
const ACTIVE = "activeTabs";
const TOKEN = "bridgeToken";
let inFlight = new Set();
const repliesInFlight = new Set();
const syncState = new Map();
function setSync(tabId, status, error=null, count=0, captureState=null) {
  syncState.set(tabId, {status,error,messageCount:count,captureState,at:new Date().toISOString()});
}

const ready = Promise.all([
  chrome.storage.local.setAccessLevel({accessLevel:"TRUSTED_CONTEXTS"}),
  chrome.storage.session.setAccessLevel({accessLevel:"TRUSTED_CONTEXTS"})
]).then(async () => {
  const saved = await chrome.storage.local.get(ACTIVE);
  if (saved[ACTIVE] !== undefined) return;
  const previous = await chrome.storage.session.get(ACTIVE);
  await chrome.storage.local.set({[ACTIVE]:previous[ACTIVE] || {}});
});
let activationChanges = Promise.resolve();

function changeActivation(update) {
  const result = activationChanges.then(update);
  activationChanges = result.catch(() => {});
  return result;
}

async function enabled() {
  await ready;
  const value = await chrome.storage.local.get(ACTIVE);
  return value[ACTIVE] || {};
}
async function getToken() {
  await ready;
  return (await chrome.storage.local.get(TOKEN))[TOKEN] || "";
}
async function api(path, method="GET", body=null) {
  const token = await getToken();
  if (!token) throw Error("token_missing");
  const response = await fetch(BASE+path,{
    method,
    headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},
    ...(body ? {body:JSON.stringify(body)} : {}),
    signal:AbortSignal.timeout(4500)
  });
  if (!response.ok) {
    if (response.status === 409) {
      const detail = (await response.json().catch(()=>null))?.detail;
      if (typeof detail === "string" && /^[a-z_]{1,60}$/.test(detail)) throw Error(detail);
    }
    throw Error("worker_http_"+response.status);
  }
  return response.json();
}
async function verifiedHealth() {
  const result = await api("/v2/health");
  if (result?.extension_id !== chrome.runtime.id)
    throw Error("worker_extension_id_mismatch");
  return result;
}
function parseChat(url) {
  try {
    const u = new URL(url);
    const match = u.origin==="https://chatgpt.com" &&
      u.pathname.match(/^(?:\/c|\/g\/g-p-[a-zA-Z0-9-]+\/c)\/([a-zA-Z0-9-]+)\/?$/);
    return match ? match[1] : null;
  } catch { return null; }
}
async function listChatTabs() {
  // Query all normal browser windows. Popup and service worker contexts must
  // never assume that "currentWindow" is the ChatGPT window.
  const tabs = await chrome.tabs.query({});
  return tabs.filter(t => t.id > 0 && parseChat(t.url || "") &&
    (!t.incognito) && (t.windowId >= 0)).map(t => ({
      tab_id: t.id, conversation_id: parseChat(t.url),
      title: (t.title || "ChatGPT").slice(0, 120),
      active: !!t.active, window_id: t.windowId
    }));
}
async function selectedChatTab(tabId, conversationId) {
  if (!Number.isSafeInteger(tabId) || tabId <= 0 ||
      typeof conversationId !== "string" || !conversationId)
    throw Error("invalid_tab_selection");
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab || tab.incognito || parseChat(tab.url || "") !== conversationId)
    throw Error("tab_closed_or_changed");
  return tab;
}
async function deactivate(tabId, expectedConversation) {
  const conversationId = await changeActivation(async () => {
    const active=await enabled();
    const existing=active[tabId];
    if (!existing || (expectedConversation && expectedConversation!==existing)) return null;
    delete active[tabId];
    syncState.delete(tabId);
    await chrome.storage.local.set({[ACTIVE]:active});
    return existing;
  });
  if (!conversationId) return;
  await chrome.tabs.sendMessage(tabId,{type:"ACTIVE_REQUEST_SNAPSHOT",observe:false,conversation_id:conversationId},
    {frameId:0}).catch(()=>{});
  await api("/v2/tabs/"+tabId+"?conversation_id="+encodeURIComponent(conversationId),"DELETE").catch(()=>{});
}
async function reconcileTab(tabId, conversationId) {
  tabId=Number(tabId);
  if (inFlight.has(tabId)) return {status:"busy"};
  const tab=await chrome.tabs.get(tabId).catch(()=>null);
  if (!tab || tab.incognito || parseChat(tab.url||"")!==conversationId) {
    await deactivate(tabId,conversationId);
    setSync(tabId,"tab_closed_or_changed");
    return syncState.get(tabId);
  }
  let result;
  const request = {type:"ACTIVE_REQUEST_SNAPSHOT",observe:true,conversation_id:conversationId};
  try {
    result=await chrome.tabs.sendMessage(tabId,request,{frameId:0});
  } catch(e) {
    // A ChatGPT tab opened before the extension was installed/reloaded has no
    // content receiver. Bootstrap only this explicitly enabled and validated tab.
    try {
      const current=await enabled();
      const stillOpen=await chrome.tabs.get(tabId);
      if (current[tabId]!==conversationId ||
          parseChat(stillOpen?.url||"")!==conversationId)
        throw Error("tab_closed_or_changed");
      await chrome.scripting.executeScript({target:{tabId},
        files:["extractor.js","bridge.js"]});
      result=await chrome.tabs.sendMessage(tabId,request,{frameId:0});
    } catch(recoveryError) {
      setSync(tabId,"content_script_not_loaded",
        String(recoveryError.message||recoveryError).slice(0,150));
      return syncState.get(tabId);
    }
  }
  if (!result?.snapshot) {
    setSync(tabId,"no_snapshot","Die Erweiterung empfängt noch keine Nachricht aus diesem Tab");
    return syncState.get(tabId);
  }
  if(result.snapshot.conversation_id!==conversationId) {
    setSync(tabId,"conversation_mismatch");
    return syncState.get(tabId);
  }
  if (inFlight.has(tabId)) return {status:"busy"};
  if ((await enabled())[tabId] !== conversationId) return {status:"disabled"};
  if (inFlight.has(tabId)) return {status:"busy"};
  inFlight.add(tabId);
  try {
    await selectedChatTab(tabId,conversationId);
    const data=result.snapshot;
    if(!Array.isArray(data.messages)) throw Error("invalid_snapshot_messages");
    await api("/v2/snapshot","POST",{...data,tab_id:tabId});
    setSync(tabId,"synced",null,data.messages.length,data.capture_state);
    await pollReadyReply(tabId,data);
  } catch(e) {
    setSync(tabId,"transfer_error",String(e.message||e).slice(0,150),
      result.snapshot.messages?.length||0);
  } finally { inFlight.delete(tabId); }
  return syncState.get(tabId);
}
async function reconcileAll() {
  const active=await enabled();
  await Promise.all(Object.entries(active).map(
    ([tab,conv])=>reconcileTab(tab,conv)));
}

async function outboundOrigin(msg) {
  const tab = await selectedChatTab(msg.tab_id,msg.conversation_id);
  if ((await enabled())[tab.id] !== msg.conversation_id) throw Error("chat_not_enabled");
  return tab;
}

async function pollReadyReply(tabId, snapshot) {
  if (snapshot.generating || !/^[a-f0-9-]{36}$/.test(snapshot.document_nonce || "") ||
      snapshot.messages.at(-1)?.role !== "assistant" || !snapshot.messages.at(-1)?.complete ||
      repliesInFlight.has(tabId)) return;
  repliesInFlight.add(tabId);
  try {
    const conversationId = snapshot.conversation_id;
    const {reply} = await api("/v2/outbound/"+tabId+"/"+encodeURIComponent(conversationId)+"/ready","POST");
    if (reply?.document_nonce === snapshot.document_nonce &&
        ["grün","rot","Weiter"].includes(reply.text))
      await sendOutbound({...reply,tab_id:tabId,conversation_id:conversationId}, true);
  } catch {
    // The outbox persists failures after a claim. The next poll may recover
    // a still-unclaimed reply, including when a compatible worker starts later.
  } finally {
    repliesInFlight.delete(tabId);
  }
}

async function sendOutbound(msg, approvedReply=false) {
  const tab = await outboundOrigin(msg);
  if (!/^[a-f0-9]{32}$/.test(msg.job_id || "") ||
      !/^[a-f0-9-]{36}$/.test(msg.document_nonce || "") ||
      typeof msg.text !== "string" || !msg.text.trim() || msg.text.length > 8000)
    throw Error("invalid_draft");
  const current = await chrome.tabs.sendMessage(tab.id,{type:"ACTIVE_REQUEST_SNAPSHOT"},{frameId:0})
    .catch(()=>null);
  if (current?.snapshot?.document_nonce !== msg.document_nonce ||
      current.snapshot.conversation_id !== msg.conversation_id) throw Error("document_changed");
  if (current.snapshot.generating) throw Error("generation_active");
  const route = {tab_id:tab.id,conversation_id:msg.conversation_id,document_nonce:msg.document_nonce};
  const path = "/v2/outbound/" + msg.job_id;
  const claim = await api(path + "/claim","POST",
    {...route,text:msg.text,...(approvedReply ? {approved_reply:true} : {})});
  let receipt;
  try {
    await outboundOrigin(msg);
    if (approvedReply && (!claim.latest_only || claim.text !== msg.text))
      throw Error("delivery_uncertain");
    receipt = await chrome.tabs.sendMessage(tab.id,{type:"ACTIVE_SEND_DRAFT",
      job:{...route,job_id:msg.job_id,text:claim.text,message_id:claim.message_id,
        answer_sha256:claim.answer_sha256,...(approvedReply ? {latest_only:true} : {})}},{frameId:0});
    if (receipt?.status !== "SENT" && receipt?.status !== "FAILED")
      throw Error("delivery_uncertain");
  } catch (error) {
    receipt = {status:"FAILED",error:error.message === "tab_closed_or_changed" ?
      error.message : "delivery_uncertain"};
  }
  try {
    await api(path + "/receipt","POST",{...receipt,claim_id:claim.claim_id});
  } catch {
    throw Error("delivery_uncertain");
  }
  return {ok:true,...receipt};
}
chrome.alarms.create("active-chat-sync",{periodInMinutes:0.5});
chrome.alarms.onAlarm.addListener(a=>{
  if(a.name==="active-chat-sync")void reconcileAll();
});
chrome.runtime.onStartup.addListener(()=>chrome.alarms.create(
  "active-chat-sync",{periodInMinutes:0.5}));
chrome.tabs.onRemoved.addListener(tabId => { void deactivate(tabId); });
chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.url && !parseChat(change.url)) void deactivate(tabId);
  else if (change.url) {
    void enabled().then(a=>{if(a[tabId] && a[tabId]!==parseChat(change.url))return deactivate(tabId);});
  }
  if (change.status === "complete") {
    void enabled().then(a=>{if(a[tabId]) return reconcileTab(tabId,a[tabId]);}).catch(()=>{});
  }
});
chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  (async()=>{
    if (msg.type === "ACTIVE_CHAT_SNAPSHOT") {
      if (!sender.tab?.id || !sender.tab.url || (sender.frameId ?? 0) !== 0 ||
          !parseChat(sender.tab.url)) return {ok:false,error:"unauthorized_tab"};
      const tabId=sender.tab.id, active=await enabled();
      if (active[tabId]!==msg.snapshot?.conversation_id ||
          active[tabId]!==parseChat(sender.tab.url)) return {ok:false,error:"disabled"};
      if (inFlight.has(tabId)) return {ok:true,status:"busy",observe:true};
      inFlight.add(tabId);
      try {
        await selectedChatTab(tabId,active[tabId]);
        const data=msg.snapshot;
        if (!Array.isArray(data.messages)) return {ok:false,error:"invalid_snapshot"};
        await api("/v2/snapshot","POST",{...data,tab_id:tabId});
        setSync(tabId,"synced",null,data.messages.length,data.capture_state);
        void pollReadyReply(tabId,data);
        return {ok:true,observe:(await enabled())[tabId]===data.conversation_id};
      } catch(e) {
        setSync(tabId,"transfer_error",String(e.message||e).slice(0,150),
          msg.snapshot?.messages?.length||0);
        return {ok:false,error:String(e.message||e),
          observe:(await enabled())[tabId]===msg.snapshot?.conversation_id};
      } finally {inFlight.delete(tabId);}
    }
    if (sender.url !== chrome.runtime.getURL("popup.html"))
      return {ok:false,error:"popup_only"};
    if (msg.type === "ACTIVE_OUTBOUND_PREVIEW") {
      const tab = await outboundOrigin(msg);
      const result = await api("/v2/outbound/"+tab.id+"/"+encodeURIComponent(msg.conversation_id));
      return {ok:true,draft:result.draft};
    }
    if (msg.type === "ACTIVE_OUTBOUND_CONFIRM") return await sendOutbound(msg);
    if (msg.type === "ACTIVE_OUTBOUND_CANCEL") {
      const tab = await outboundOrigin(msg);
      const result = await api("/v2/outbound/"+tab.id+"/"+encodeURIComponent(msg.conversation_id));
      if (!/^[a-f0-9]{32}$/.test(msg.job_id || "") || result.draft?.job_id !== msg.job_id)
        throw Error("draft_not_current");
      return await api("/v2/outbound/"+msg.job_id+"/cancel","POST");
    }
    if (msg.type==="ACTIVE_GET") {
      const active=await enabled();
      const tabs=await listChatTabs();
      let connected=false, connectionError=null;
      try { await verifiedHealth(); connected=true; }
      catch(e) { connectionError=String(e.message||e); }
      return {ok:true, connected, connectionError, tokenSaved:!!(await getToken()),
        tabs:tabs.map(t=>({...t,enabled:active[t.tab_id]===t.conversation_id,
          sync:syncState.get(t.tab_id)||null})),
        count:Object.keys(active).length, extensionId:chrome.runtime.id};
    }
    if (msg.type==="ACTIVE_SET_TOKEN") {
      if (typeof msg.token!=="string" || msg.token.length<32 || msg.token.length>256)
        return {ok:false,error:"invalid_token"};
      await chrome.storage.local.set({[TOKEN]:msg.token});
      return {ok:true};
    }
    if (msg.type==="ACTIVE_SYNC_NOW") {
      const tab=await selectedChatTab(msg.tab_id,msg.conversation_id);
      const active=await enabled();
      if (active[tab.id]!==msg.conversation_id)
        return {ok:false,error:"chat_not_enabled"};
      return {ok:true,sync:await reconcileTab(tab.id,msg.conversation_id)};
    }
    if (msg.type==="ACTIVE_TOGGLE" || msg.type==="ACTIVE_ENABLE") {
      const tab=await selectedChatTab(msg.tab_id,msg.conversation_id);
      const active=await enabled();
      if (msg.type==="ACTIVE_TOGGLE" && active[tab.id]===msg.conversation_id) {
        await deactivate(tab.id,msg.conversation_id);
        return {ok:true,active:false};
      }
      // Activation is always explicit, scoped to the selected tab + chat ID.
      await verifiedHealth();
      await changeActivation(async () => {
        const selected=await selectedChatTab(tab.id,msg.conversation_id);
        if (msg.type==="ACTIVE_ENABLE" && !selected.active) throw Error("tab_not_active");
        const current=await enabled();
        current[tab.id]=msg.conversation_id;
        await chrome.storage.local.set({[ACTIVE]:current});
      });
      const sync=await reconcileTab(tab.id,msg.conversation_id);
      return {ok:true,active:true,sync};
    }
    return {ok:false,error:"unknown_message"};
  })().then(reply,e=>reply({ok:false,error:String(e.message||e)}));
  return true;
});
